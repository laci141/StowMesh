"""One text SKU cannot identify one of two owners' articles."""
from stowmesh.web import master
from tests.test_web_master import csrf, wm  # noqa: F401


def test_label_page_requires_resolving_ambiguous_sku(wm, monkeypatch, tmp_path):
    wm.do("save_item", wm.clerk_ctx, erp_system_id=wm.local, sku="X-100", name="ALTERNATE")
    monkeypatch.setattr(master, "PDF_DIR", str(tmp_path))
    response = wm.c.post("/web/labels", data=dict(csrf=csrf(wm.c), kind="items",
                                                  codes="X-100", sheet="roll_62x40"))
    assert response.status_code in (200, 400, 409, 422)
    assert not list(tmp_path.glob("*.pdf"))
