"""Z76: printing labels into a PDF for a usual printer (POST, because there can be more codes than fit into a query).

The layout of the sheet is set by the caller by the sheet of stickers: cols × rows on A4, margins and gaps in mm; border = a frame
around the label for a test print. A label printer with a roll: page_mm = the size of one label (e.g. 62 × 40), cols =
rows = 1 — every label is one page and the printer cuts it after the page. Every logged-in warehouse employee may print.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import labels
from ..labels_pdf import A4, MAX_LABELS, render
from .auth import staff
from .errors import ApiError

router = APIRouter(prefix="/v1/labels", tags=["printing"], dependencies=[Depends(staff)])

MM = Annotated[float, Field(ge=0, le=100)]


class Layout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_mm: tuple[Annotated[float, Field(ge=20, le=500)], Annotated[float, Field(ge=10, le=1000)]] = A4
    cols: int = Field(3, ge=1, le=20)
    rows: int = Field(8, ge=1, le=40)
    margin_mm: tuple[MM, MM] = (5.0, 5.0)
    gap_mm: tuple[MM, MM] = (0.0, 0.0)
    border: bool = False


class LabelRequest(Layout):
    kind: Literal["tags", "items", "locations"]
    codes: list[Annotated[str, Field(max_length=64)]] | None = Field(None, max_length=MAX_LABELS)
    item_ids: list[int] | None = Field(None, max_length=MAX_LABELS)
    warehouse_id: int | None = None
    prefix: str | None = Field(None, max_length=20)


@router.post("", summary="A PDF with labels: tags (tags), items (items) or locations (locations)",
             response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def print_labels(body: LabelRequest, request: Request):
    with request.app.state.db.connect() as c:
        if body.kind == "tags":
            items = labels.tag_labels(c, body.codes)
        elif body.kind == "items":
            items = labels.item_labels(c, body.item_ids)
        else:
            if body.warehouse_id is None:
                raise ApiError(422, "warehouse_required", "Location labels need a warehouse (warehouse_id)")
            items = labels.location_labels(c, body.warehouse_id, body.codes, body.prefix)
    try:
        pdf = render(items, cols=body.cols, rows=body.rows, page=body.page_mm, margin=body.margin_mm,
                     gap=body.gap_mm, border=body.border)
    except ValueError as e:
        raise ApiError(422, "bad_payload", e.args[0]) from None
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="stowmesh-{body.kind}.pdf"'})
