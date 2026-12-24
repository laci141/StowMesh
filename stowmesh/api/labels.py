"""Z76: printing labels into a PDF for a usual printer (POST, because there can be more codes than fit into a query).

The layout of the sheet is set by the caller by the sheet of stickers: cols × rows on A4, margins and gaps in mm; border = a frame
around the label for a test print. A label printer with a roll: page_mm = the size of one label (e.g. 62 × 40), cols =
rows = 1 — every label is one page and the printer cuts it after the page. Every logged-in warehouse employee may print.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import labels, printing
from ..core import S
from ..labels_pdf import A4, MAX_LABELS, render
from .auth import staff
from .errors import ApiError
from .warehouse_scope import check_asked, check_row, check_tags
from .reads import LIMIT, TOP, row_out

router = APIRouter(prefix="/v1/labels", tags=["printing"], dependencies=[Depends(staff)])
jobs = APIRouter(prefix="/v1/print-jobs", tags=["printing"], dependencies=[Depends(staff)])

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


def _pdf(pdf, name):
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: int
    kind: Literal["parcel", "item", "location", "tag"]
    template: dict


@router.get("/preview", summary="PDF preview of the warehouse's label template with sample data (Z88)",
            response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def preview(request: Request, warehouse_id: int, kind: Literal["parcel", "item", "location", "tag"],
            template_code: str | None = None):
    with request.app.state.db.connect() as c:
        return _pdf(printing.preview_pdf(c, warehouse_id, kind, code=template_code), f"stowmesh-{kind}-preview.pdf")


@router.post("/preview", summary="PDF preview of a template from an editor with sample data (Z88)",
             response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def preview_template(body: PreviewRequest, request: Request):
    check_asked(request, request.state.who, body.warehouse_id)
    with request.app.state.db.connect() as c:
        return _pdf(printing.preview_pdf(c, body.warehouse_id, body.kind, templ=body.template),
                    f"stowmesh-{body.kind}-preview.pdf")


@jobs.get("", summary="The last print jobs of a warehouse (Z88)")
def print_jobs(request: Request, warehouse_id: int, limit: int = Query(50, ge=1, le=500)):
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} j.id, j.kind, j.template_code, j.outbound_order_id, o.erp_doc_no, j.label_count, j.status,
       j.tries, j.error, p.code AS printer, j.created_at, j.sent_at
  FROM {S}.print_job j LEFT JOIN {S}.printer p ON p.id = j.printer_id
  LEFT JOIN {S}.outbound_order o ON o.id = j.outbound_order_id
 WHERE j.warehouse_id = %(w)s ORDER BY j.id DESC {LIMIT[c.dialect]}""", {"w": warehouse_id, "limit": limit})
    return {"jobs": [row_out(r) for r in rows]}


@jobs.get("/{job_id}/pdf", summary="PDF of the parcel labels of a print job (Z88)",
          response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def print_job_pdf(request: Request, job_id: int):
    with request.app.state.db.connect() as c:
        check_row(request, request.state.who, c.scalar(f"SELECT warehouse_id FROM {S}.print_job WHERE id = %(j)s",
                                                       {"j": job_id}), "Print job {id} does not exist", id=job_id)
        return _pdf(printing.job_preview_pdf(c, job_id), f"stowmesh-job-{job_id}.pdf")


@router.post("", summary="A PDF with labels: tags (tags), items (items) or locations (locations)",
             response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def print_labels(body: LabelRequest, request: Request):
    with request.app.state.db.connect() as c:
        if body.kind == "tags":
            check_tags(c, request, request.state.who, body.codes)
            items = labels.tag_labels(c, body.codes)
        elif body.kind == "items":
            items = labels.item_labels(c, body.item_ids)
        else:
            if body.warehouse_id is None:
                raise ApiError(422, "warehouse_required", "Location labels need a warehouse (warehouse_id)")
            check_asked(request, request.state.who, body.warehouse_id)
            items = labels.location_labels(c, body.warehouse_id, body.codes, body.prefix)
    try:
        pdf = render(items, cols=body.cols, rows=body.rows, page=body.page_mm, margin=body.margin_mm,
                     gap=body.gap_mm, border=body.border)
    except ValueError as e:
        raise ApiError(422, "bad_payload", e.args[0]) from None
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="stowmesh-{body.kind}.pdf"'})
