"""Findings of review v17 (19. 12. 2026, main 3c8c248; Stowmesh-private/design/recenzie/v17_main_review_3c8c248.md) —
regression tests. Every dialect of the world fixture.

V1: an item message checked the newest applied version before the write; an older version that ran in between
    overwrote the item written by a newer one and ended as applied.
"""
from stowmesh import inbox
from stowmesh.ddl import upgrade_erp_versions
from tests.test_inbox import erp, outbox  # noqa: F401

S = "stowmesh"


def _item_name(w, sku):
    with w.db.connect() as c:
        return c.scalar(f"SELECT name FROM {S}.item WHERE sku = %(s)s", {"s": sku})


def _newer_inside_older(monkeypatch, erp, doc, newer):  # noqa: F811
    """Runs the item message `newer` between the version check of version 1 and its write."""
    original = inbox.HANDLERS["item"]

    def after_version_check(db, ctx, m, payload):
        if m.erp_version == 1 and m.erp_doc_id == doc:
            assert erp("item", "upsert", doc, *newer)["status"] == "applied"
        return original(db, ctx, m, payload)

    monkeypatch.setitem(inbox.HANDLERS, "item", after_version_check)


def test_V1_item_latest_wins_on_create(world, erp, monkeypatch):  # noqa: F811
    """Neither version has created the item yet: version 2 creates it inside version 1, version 1 ends superseded."""
    _newer_inside_older(monkeypatch, erp, "V17A", (2, {"sku": "V17A", "name": "new", "barcodes": ["8580017000021"]}))
    old = erp("item", "upsert", "V17A", 1, {"sku": "V17A", "name": "old", "barcodes": ["8580017000014"]})
    assert old["status"] == "superseded", old
    assert _item_name(world, "V17A") == "new"
    with world.db.connect() as c:
        codes = c.column(f"SELECT b.barcode FROM {S}.item_barcode b JOIN {S}.item i ON i.id = b.item_id "
                         "WHERE i.sku = 'V17A'")
        assert codes == ["8580017000021"]
        assert c.scalar(f"SELECT erp_version FROM {S}.erp_item_ref WHERE erp_code = 'V17A'") == 2


def test_V1_item_latest_wins_on_update(world, erp, monkeypatch):  # noqa: F811
    """The item exists (version 1 applied earlier under another code is not involved): version 3 runs inside version 2
    of the same code — version 2 must not overwrite it; a repeated version 3 stays applied."""
    assert erp("item", "upsert", "V17B", 1, {"sku": "V17B", "name": "first"})["status"] == "applied"
    original = inbox.HANDLERS["item"]

    def after_version_check(db, ctx, m, payload):
        if m.erp_version == 2 and m.erp_doc_id == "V17B":
            assert erp("item", "upsert", "V17B", 3, {"sku": "V17B", "name": "third", "is_active": False})["status"] \
                == "applied"
        return original(db, ctx, m, payload)

    monkeypatch.setitem(inbox.HANDLERS, "item", after_version_check)
    second = erp("item", "upsert", "V17B", 2, {"sku": "V17B", "name": "second"})
    assert second["status"] == "superseded" and second["result"]["current_version"] == 3, second
    assert _item_name(world, "V17B") == "third"
    with world.db.connect() as c:
        assert not c.scalar(f"SELECT is_active FROM {S}.item WHERE sku = 'V17B'")
    again = erp("item", "upsert", "V17B", 3, {"sku": "V17B", "name": "third", "is_active": False})
    assert again["status"] == "applied" and again.get("replayed"), again


def test_upgrade_erp_versions(world):
    assert upgrade_erp_versions(world.db) == []
