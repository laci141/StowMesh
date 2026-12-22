"""One label identity policy across formats, and a print job keeps its original resolution."""
from stowmesh import labels
from stowmesh.core import DomainError, tag_code
from tests.test_printing import zebra  # noqa: F401


def test_reprint_unissued_tag_never_reaches_transport(world, zebra):
    w = world
    code = tag_code(900000001)
    with w.db.connect() as c:
        try:
            labels.tag_labels(c, [code])
        except DomainError as exc:
            assert exc.code in ("bad_tag", "tag_not_printed")
        else:
            raise AssertionError("PDF accepted an unissued code")
    try:
        w.do("print_labels", w.clerk_ctx, warehouse_id=w.wh, kind="tag", codes=[code])
    except DomainError as exc:
        assert exc.code in ("bad_tag", "tag_not_printed")
    assert not zebra.sent, "ZPL printed a tag that a receiving scan will refuse"


def test_reprint_uses_original_job_resolution(world, zebra):
    w = world
    opts = dict(warehouse_id=w.wh, kind="location", codes=["A-01"])
    job = w.do("print_labels", w.clerk_ctx, **opts)
    original = zebra.sent[-1][1]
    w.do("upsert_printer", w.clerk_ctx, warehouse_id=w.wh, code="ZT230",
         name="Replacement", address="10.0.0.5", dpi=300)
    w.do("print_labels", w.clerk_ctx, **opts)
    corrected = zebra.sent[-1][1]
    assert corrected != original
    before = len(zebra.sent)
    try:
        w.do("reprint_job", w.clerk_ctx, job_id=job["job_id"])
    except DomainError as exc:
        assert exc.code == "bad_printer"
        assert len(zebra.sent) == before
    else:
        assert len(zebra.sent) == before + 1 and zebra.sent[-1][1] == corrected
