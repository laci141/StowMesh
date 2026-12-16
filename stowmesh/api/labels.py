"""Z76: tlač štítkov do PDF pre bežnú tlačiareň (POST, lebo kódov môže byť viac, ako sa zmestí do dotazu).

Rozloženie hárku nastaví volajúci podľa aršíka samolepiek: cols × rows na A4, okraje a medzery v mm; border = rámik
okolo štítka na skúšobnú tlač. Tlačiareň štítkov s rolkou: page_mm = rozmer jedného štítka (napr. 62 × 40), cols =
rows = 1 — každý štítok je jedna strana a tlačiareň ho po strane odreže. Tlačiť smie každý prihlásený zamestnanec skladu.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import labels
from ..labels_pdf import A4, MAX_LABELS, render
from .auth import staff
from .errors import ApiError

router = APIRouter(prefix="/v1/labels", tags=["tlač"], dependencies=[Depends(staff)])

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


@router.post("", summary="PDF so štítkami: nálepky (tags), artikle (items) alebo lokácie (locations)",
             response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def print_labels(body: LabelRequest, request: Request):
    with request.app.state.db.connect() as c:
        if body.kind == "tags":
            items = labels.tag_labels(c, body.codes)
        elif body.kind == "items":
            items = labels.item_labels(c, body.item_ids)
        else:
            if body.warehouse_id is None:
                raise ApiError(422, "warehouse_required", "Štítky lokácií potrebujú sklad (warehouse_id)")
            items = labels.location_labels(c, body.warehouse_id, body.codes, body.prefix)
    try:
        pdf = render(items, cols=body.cols, rows=body.rows, page=body.page_mm, margin=body.margin_mm,
                     gap=body.gap_mm, border=body.border)
    except ValueError as e:
        raise ApiError(422, "bad_payload", str(e)) from None
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="stowmesh-{body.kind}.pdf"'})
