"""Reading issues without a document (Z63) and loans (Z64) over HTTP: issue reasons, issues with lines, borrowers,
loans (who has what, overdue, history by borrower and item).

Rules as in reads.py. An ERP adapter token must not do these reads — it gets an issue as the message stock.issued,
loans and borrowers it does not see at all. Personal data (M13): borrowers and loans are seen only by lending, the office
and the supervisor; to other warehouse roles an issue does not show who made it and to whom it went.
"""
from datetime import date

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, normalize_code
from ..i18n import Msg
from .auth import Principal, staff, user
from .errors import ApiError
from .warehouse_scope import check_row, filter_value
from .documents import _filters, _not_found
from .reads import MAX_LIMIT, page, row_out

router = APIRouter(prefix="/v1", tags=["reading"], dependencies=[Depends(staff)])
PEOPLE_ROLES = frozenset(("lender", "office", "supervisor"))
ISSUE_HIDDEN = ("created_by", "created_by_name", "recipient")


def loan_reader(who: Principal = Depends(user)) -> Principal:
    if not who.roles & PEOPLE_ROLES:
        raise ApiError(403, "forbidden", "Loans are seen only by the role {roles}", roles=", ".join(sorted(PEOPLE_ROLES)))
    return who


def _issue_out(r, who):
    out = row_out(r)
    if not who.roles & PEOPLE_ROLES:
        for k in ISSUE_HIDDEN:
            out.pop(k, None)
    return out


@router.get("/issue-reasons", summary="Reasons of an issue without a document")
def issue_reasons(request: Request):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name, project_required FROM {S}.issue_reason ORDER BY code")
    return {"rows": [{**row_out(r), "project_required": bool(r.project_required)} for r in rows]}


@router.get("/projects", summary="Active projects to choose from at an issue (Z74)")
def projects(request: Request):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name FROM {S}.project WHERE is_active = %(a)s ORDER BY code", {"a": True})
    return {"rows": [row_out(r) for r in rows]}


# ------------------------------------------------------------------ issues

ISSUE = """i.id AS issue_id, i.issue_no, i.warehouse_id, i.reason_code, r.name AS reason_name, i.owner_id,
       i.erp_system_id, i.recipient, i.note, i.loan_id, i.created_by, u.display_name AS created_by_name,
       i.created_at"""
ISSUE_FROM = f"""FROM {S}.stock_issue i JOIN {S}.issue_reason r ON r.code = i.reason_code
  JOIN {S}.app_user u ON u.id = i.created_by"""


@router.get("/issues", summary="Issues without a document (filters: warehouse, reason, loan), newest last")
def issues(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
           reason_code: list[str] = Query([], description="One or more reasons"),
           loan_id: int | None = None, after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id}
    where = ["i.id > %(after)s"] + _filters(p, i__warehouse_id=filter_value(request, who, warehouse_id), i__reason_code=reason_code,
                                            i__loan_id=loan_id)
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, ISSUE, f"{ISSUE_FROM} WHERE {' AND '.join(where)}", p,
                         order="i.id", last="issue_id", limit=limit)
    return {"rows": [_issue_out(r, who) for r in rows], "next_after_id": nxt}


@router.get("/issues/{issue_id}", summary="An issue with lines (location, item, lot, count, hold)")
def issue(issue_id: int, request: Request, who: Principal = Depends(user)):
    p = {"i": issue_id}
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {ISSUE} {ISSUE_FROM} WHERE i.id = %(i)s", p)
        if head is None:
            raise _not_found(Msg("Issue"), issue_id)
        check_row(request, who, head.warehouse_id, "{what} {id} does not exist", what=Msg("Issue"), id=issue_id)
        lines = c.all(f"""
SELECT m.id AS movement_id, m.from_location_id AS location_id, l.code AS location_code, m.item_id, it.sku,
       it.name AS item_name, it.uom, m.lot_id, m.from_hold AS hold_code, m.qty
  FROM {S}.stock_movement m JOIN {S}.location l ON l.id = m.from_location_id JOIN {S}.item it ON it.id = m.item_id
 WHERE m.issue_id = %(i)s ORDER BY m.id""", p)
    return {**_issue_out(head, who), "lines": [row_out(r) for r in lines]}


# ------------------------------------------------------------------ borrowers and loans

BORROWER = """b.id AS borrower_id, b.ident, b.name, b.user_id, b.note, b.is_active,
       COALESCE(o.open_loans, 0) AS open_loans, COALESCE(o.overdue_loans, 0) AS overdue_loans"""
BORROWER_FROM = f"""FROM {S}.borrower b
  LEFT JOIN (SELECT borrower_id, COUNT(*) AS open_loans,
                    SUM(CASE WHEN due_on < %(today)s THEN 1 ELSE 0 END) AS overdue_loans
               FROM {S}.loan WHERE status = 'open' GROUP BY borrower_id) o ON o.borrower_id = b.id"""


@router.get("/borrowers", summary="Borrowers of loans (also by identifier) with the number of unreturned ones")
def borrowers(request: Request, _: Principal = Depends(loan_reader), ident: str | None = Query(None, description="Identifier (a card scan)"),
              active: bool | None = None, user_id: int | None = None,
              after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id, "today": date.today()}
    where = ["b.id > %(after)s"] + _filters(p, b__ident=normalize_code(ident) if ident is not None else None,
                                            b__user_id=user_id)
    if active is not None:
        where.append("b.is_active = %(active)s")
        p["active"] = active
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, BORROWER, f"{BORROWER_FROM} WHERE {' AND '.join(where)}", p,
                         order="b.id", last="borrower_id", limit=limit)
    return {"rows": [row_out(r) for r in rows], "next_after_id": nxt}


LOAN = """n.id AS loan_id, n.loan_no, n.warehouse_id, n.status, n.borrower_id, b.ident, b.name AS borrower_name,
       n.item_id, it.sku, it.name AS item_name, it.uom, n.qty, n.returned_qty, n.lost_qty,
       n.qty - n.returned_qty - n.lost_qty AS outstanding_qty, n.from_location_id, l.code AS from_location_code,
       l.kind AS from_location_kind, n.due_on, CASE WHEN n.status = 'open' AND n.due_on < %(today)s THEN 1 ELSE 0 END AS overdue, n.note,
       n.created_by, u.display_name AS created_by_name, n.created_at, n.closed_at"""
LOAN_FROM = f"""FROM {S}.loan n JOIN {S}.borrower b ON b.id = n.borrower_id JOIN {S}.item it ON it.id = n.item_id
  JOIN {S}.location l ON l.id = n.from_location_id JOIN {S}.app_user u ON u.id = n.created_by"""


def _loan_out(r):
    return {**row_out(r), "overdue": bool(r.overdue)}


@router.get("/loans", summary="Loans (filters: state, overdue, borrower, item, warehouse)")
def loans(request: Request, who: Principal = Depends(loan_reader), warehouse_id: int | None = None,
          status: list[str] = Query([], description="open, closed"),
          overdue: bool = Query(False, description="Only open ones past the return due date"),
          borrower_id: int | None = None, ident: str | None = Query(None, description="Identifier of the borrower"),
          item_id: int | None = None, after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id, "today": date.today()}
    where = ["n.id > %(after)s"] + _filters(p, n__warehouse_id=filter_value(request, who, warehouse_id), n__status=status,
                                            n__borrower_id=borrower_id, n__item_id=item_id,
                                            b__ident=normalize_code(ident) if ident is not None else None)
    if overdue:
        where.append("n.status = 'open' AND n.due_on < %(today)s")
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, LOAN, f"{LOAN_FROM} WHERE {' AND '.join(where)}", p,
                         order="n.id", last="loan_id", limit=limit)
    return {"rows": [_loan_out(r) for r in rows], "next_after_id": nxt}


@router.get("/loans/{loan_id}", summary="A loan with movements (lending, returns, loss)")
def loan(loan_id: int, request: Request, who: Principal = Depends(loan_reader)):
    p = {"n": loan_id, "today": date.today()}
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {LOAN} {LOAN_FROM} WHERE n.id = %(n)s", p)
        if head is None:
            raise _not_found(Msg("Loan"), loan_id)
        check_row(request, who, head.warehouse_id, "{what} {id} does not exist", what=Msg("Loan"), id=loan_id)
        moves = c.all(f"""
SELECT m.id AS movement_id, m.occurred_at, m.kind, m.qty, m.lot_id, m.from_location_id, m.to_location_id,
       m.to_hold AS hold_code, m.issue_id, m.user_id, u.display_name AS user_name
  FROM {S}.stock_movement m JOIN {S}.app_user u ON u.id = m.user_id
 WHERE m.loan_id = %(n)s ORDER BY m.id""", p)
    return {**_loan_out(head), "movements": [row_out(r) for r in moves]}
