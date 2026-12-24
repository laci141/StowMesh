"""Z80: admin from the app — creating a location with the locations role and users with roles (admin), also via HTTP."""
import pytest

from stowmesh.admin import ASSIGNABLE, layout_codes, put_user
from stowmesh.api.auth import set_pin
from stowmesh.core import Ctx
from stowmesh.domain import DomainError, _insert
from tests.test_api import Api

S = "stowmesh"


@pytest.fixture(scope="module")
def adm(world):
    w = world
    with w.db.begin() as c:
        w.admin = _insert(c, "app_user", dict(login="spravca", display_name="Správca"))
        w.shelver = _insert(c, "app_user", dict(login="regaly", display_name="Lokácie"))
        _insert(c, "user_role", dict(user_id=w.admin, role="admin"), returning=False)
        _insert(c, "user_role", dict(user_id=w.shelver, role="locations"), returning=False)
    w.admin_ctx, w.shelver_ctx = Ctx(user_id=w.admin), Ctx(user_id=w.shelver)
    w.api = Api(w)                                     # also the erp service account (integration role)
    return w


def err(w, command, ctx, **kw):
    with pytest.raises(DomainError) as e:
        w.do(command, ctx=ctx, **kw)
    return e.value.code


def test_create_location_needs_the_right(adm):
    w = adm
    for ctx in (w.ctx, w.boss_ctx, w.clerk_ctx):                 # worker, lead, office without the right
        assert err(w, "create_location", ctx, code="B-01-1", zone_code="B") == "forbidden"
    r = w.do("create_location", ctx=w.shelver_ctx, code=" b-01-1 ", zone_code="b")
    assert {k: r[k] for k in ("code", "kind", "zone_code", "zone_created", "warehouse_id")} == \
        {"code": "B-01-1", "kind": "storage", "zone_code": "B", "zone_created": True, "warehouse_id": w.wh}
    r2 = w.do("create_location", ctx=w.admin_ctx, code="B-01-2", zone_code="B", kind="pick")
    assert r2["zone_created"] is False and r2["kind"] == "pick"
    with w.db.connect() as c:
        z = c.all(f"SELECT DISTINCT zone_id FROM {S}.location WHERE id IN (%(a)s, %(b)s)",
                  {"a": r["location_id"], "b": r2["location_id"]})
        assert len(z) == 1
        assert c.scalar(f"SELECT name FROM {S}.zone WHERE id = %(z)s", {"z": z[0].zone_id}) == "B"


def test_create_location_refuses_ambiguous_codes(adm):
    w = adm
    (tg,) = w.tags(1)
    w.do("import_tags", ctx=w.admin_ctx, codes=["KOD123"], source="DOCHADZKA")
    w.do("add_item_barcodes", ctx=w.clerk_ctx, erp_system_id=w.erp, erp_code="X100", barcodes=["8580000000017"])
    cases = (("A-01", "duplicate"), ("TG0000000018", "bad_code"), (tg, "bad_code"), ("KOD123", "code_taken"),
             ("8580000000017", "code_taken"), ("", "bad_code"), ("A_01", "bad_code"), ("X" * 21, "bad_code"))
    for code, want in cases:
        assert err(w, "create_location", w.shelver_ctx, code=code, zone_code="B") == want, code
    assert err(w, "create_location", w.shelver_ctx, code="B-09", zone_code="") == "bad_code"
    assert err(w, "create_location", w.shelver_ctx, code="B-09", zone_code="B", kind="tag") == "invalid_value"
    assert err(w, "create_location", w.shelver_ctx, code="B-09", zone_code="B", warehouse_id=999) == "not_found"


def test_create_location_without_warehouse_needs_single_one(adm):
    w = adm
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="W9", name="Druhý"))
    try:
        assert err(w, "create_location", w.shelver_ctx, code="C-01", zone_code="C") == "warehouse_required"
        r = w.do("create_location", ctx=w.shelver_ctx, code="A-01", zone_code="A", warehouse_id=wh2)
        assert r["warehouse_id"] == wh2                                  # the same code in another warehouse is allowed
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.location WHERE warehouse_id = %(w)s", {"w": wh2})
            c.execute(f"DELETE FROM {S}.zone WHERE warehouse_id = %(w)s", {"w": wh2})
            c.execute(f"DELETE FROM {S}.warehouse WHERE id = %(w)s", {"w": wh2})


def test_layout_codes():
    assert layout_codes({"racks": ["a", "B"], "sections": 2, "shelves": 3})[:4] == \
        ["A-01-1", "A-01-2", "A-01-3", "A-02-1"]
    assert len(layout_codes({"racks": ["A", "B"], "sections": 2, "shelves": 3})) == 12
    assert layout_codes({"racks": ["R1"], "shelves": 2}) == ["R1-1", "R1-2"]
    assert layout_codes({"racks": ["C"], "sections": 1, "shelves": 1, "pattern": "p{rack}{section:03d}x{shelf:2d}"}) \
        == ["PC001X 1"]                                  # create_locations checks the format (bad_code)
    for t in ({}, {"racks": []}, {"racks": ["A-1"]}, {"racks": ["A"], "shelves": 0}, {"racks": ["A"], "sections": 100},
              {"racks": ["A"], "shelves": True}, {"racks": ["A"], "pattern": "{rack}-{section}"},
              {"racks": ["A"], "sections": 2, "pattern": "{rack}-{shelf}"}, {"racks": ["A"], "pattern": "{shelf}"},
              {"racks": ["A"], "pattern": "{rack}-{level}"}, {"racks": ["A"], "levels": 2},
              {"racks": [f"R{i}" for i in range(20)], "sections": 10, "shelves": 6}):
        with pytest.raises(DomainError):
            layout_codes(t)


def test_create_locations_in_bulk(adm):
    w = adm
    t = {"racks": ["E", "F"], "sections": 3, "shelves": 4}
    assert err(w, "create_locations", w.ctx, zone_code="E", template=t) == "forbidden"
    pv = w.do("create_locations", ctx=w.shelver_ctx, zone_code="e", template=t, preview=True)
    assert (pv["created"], len(pv["codes"]), pv["conflicts"], pv["codes"][0]) == (0, 24, [], "E-01-1")
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code = 'E-01-1'")
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.zone WHERE code = 'E'")
    r = w.do("create_locations", ctx=w.shelver_ctx, zone_code="E", template=t)
    assert (r["created"], r["zone_created"]) == (24, True)

    # all or nothing: one collision = nothing is created and the error lists the collisions
    with pytest.raises(DomainError) as e:
        w.do("create_locations", ctx=w.shelver_ctx, zone_code="E", codes=["G-1", "e-01-1", "G-2", "TG0000000018"])
    assert e.value.code == "duplicate" and e.value.data["conflicts_total"] == 2
    assert [x["code"] for x in e.value.data["conflicts"]] == ["E-01-1", "TG0000000018"]
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE code IN ('G-1', 'G-2')")
    pv = w.do("create_locations", ctx=w.shelver_ctx, zone_code="E", codes=["G-1", "E-01-1"], preview=True)
    assert [(x["code"], x["error"]) for x in pv["conflicts"]] == [("E-01-1", "duplicate")]

    for kw in (dict(), dict(codes=["G-1"], template=t), dict(codes=[]), dict(codes=["G-1", "g-1"]),
               dict(codes=[f"G-{i}" for i in range(1001)])):
        assert err(w, "create_locations", w.shelver_ctx, zone_code="E", **kw) == "invalid_value", kw
    r = w.do("create_locations", ctx=w.admin_ctx, zone_code="G", codes=["G-1", "G-2"], kind="pick")
    assert (r["created"], r["zone_created"], r["kind"]) == (2, True, "pick")


def roles_of(w, login):
    with w.db.connect() as c:
        return sorted(c.column(f"SELECT r.role FROM {S}.user_role r JOIN {S}.app_user u ON u.id = r.user_id "
                               "WHERE u.login = %(l)s", {"l": login}))


def test_save_user(adm):
    w = adm
    for ctx in (w.ctx, w.boss_ctx, w.clerk_ctx, w.shelver_ctx):
        assert err(w, "save_user", ctx, login="fero", name="Fero", roles=["picker"]) == "forbidden"
    r = w.do("save_user", ctx=w.admin_ctx, login="fero", name=" Fero Mrkva ", roles=["picker", "locations", "picker"])
    assert (r["created"], r["roles"], r["is_active"]) == (True, ["locations", "picker"], True)
    assert roles_of(w, "fero") == ["locations", "picker"]
    r2 = w.do("save_user", ctx=w.admin_ctx, login="fero", name="Fero", roles=["receiver"])
    assert (r2["created"], r2["user_id"]) == (False, r["user_id"]) and roles_of(w, "fero") == ["receiver"]
    for kw, want in ((dict(login="x", name="X", roles=[]), "invalid_value"),
                     (dict(login="ok-1", name=" ", roles=[]), "invalid_value"),
                     (dict(login="ok-1", name="X", roles=["integration"]), "invalid_value"),
                     (dict(login="ok-1", name="X", roles=["boss"]), "invalid_value"),
                     (dict(login="erp", name="ERP", roles=["picker"]), "service_account"),
                     (dict(login="spravca", name="Správca", roles=["picker"]), "own_admin"),
                     (dict(login="spravca", name="Správca", roles=["admin"], is_active=False), "own_admin")):
        assert err(w, "save_user", w.admin_ctx, **kw) == want, kw
    assert roles_of(w, "spravca") == ["admin"]
    assert set(ASSIGNABLE) >= {"admin", "locations"} and "integration" not in ASSIGNABLE


def test_users_over_http(adm):
    w = adm
    api = w.api
    set_pin(w.db, "spravca", "246810")
    set_pin(w.db, "regaly", "135790")
    boss = api.login(api.rf2, "spravca", "246810")
    h = {"Authorization": f"Bearer {boss}"}
    shelver = api.login(api.rf1, "regaly", "135790")
    me = api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {shelver}"}).json()
    assert me["commands"] == ["create_location", "create_locations", "update_location"]

    assert api.client.get("/v1/users", headers={"Authorization": f"Bearer {shelver}"}).status_code == 403
    r = api.cmd("save_user", boss, login="miro", name="Miro", roles=["receiver", "locations"])
    assert r.status_code == 200, r.text
    lst = api.client.get("/v1/users", headers=h).json()
    miro = next(u for u in lst["rows"] if u["login"] == "miro")
    assert (miro["roles"], miro["has_pin"], miro["is_active"], miro["service"]) == \
        (["locations", "receiver"], False, True, False)
    assert "integration" not in lst["roles_assignable"] and lst["me"] == w.admin
    assert not any(u["login"] == "scheduler" for u in lst["rows"])

    assert api.post("/v1/users/miro/pin", boss, pin="12").status_code == 422
    assert api.post("/v1/users/miro/pin", boss, pin="abcdef").json()["error"] == "bad_pin"
    assert api.post("/v1/users/nikto/pin", boss, pin="111222").status_code == 404
    assert api.post("/v1/users/miro/pin", shelver, pin="111222").status_code == 403
    assert api.post("/v1/users/miro/pin", boss, pin="111222").json() == {"login": "miro", "pin_set": True}
    miro_tok = api.login(api.rf1, "miro", "111222")
    loc = api.cmd("create_location", miro_tok, code="D-01-1", zone_code="D")
    assert loc.status_code == 200 and loc.json()["code"] == "D-01-1"
    dup = api.cmd("create_location", miro_tok, code="D-01-1", zone_code="D")
    assert (dup.status_code, dup.json()["error"]) == (409, "duplicate")
    bad = api.cmd("create_location", miro_tok, code="D 01", zone_code="D")
    assert (bad.status_code, bad.json()["error"]) == (422, "bad_code")
    zones = api.client.get("/v1/zones", headers={"Authorization": f"Bearer {miro_tok}"}).json()["rows"]
    d = next(z for z in zones if z["code"] == "D")
    assert (d["locations"], d["last_code"]) == (1, "D-01-1")

    off = api.cmd("save_user", boss, login="miro", name="Miro", roles=["receiver"], is_active=False)
    assert off.status_code == 200, off.text
    gone = api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {miro_tok}"})
    assert gone.status_code == 401                                       # disabled user: the session has ended
    assert api.post("/v1/auth/login", api.rf1, login="miro", pin="111222").status_code == 401
    assert api.post("/v1/users/erp/pin", boss, pin="111222").json()["error"] == "service_account"


def test_free_receipt_offered_only_with_a_local_docs_system(adm):
    """/me hides receipt without a document until the DB has a system whose documents start in the warehouse."""
    w = adm
    api = w.api
    set_pin(w.db, "jano", "112233")

    def commands():
        tok = api.login(api.rf1, "jano", "112233")
        return api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()["commands"]

    assert "receive" in commands() and "receive_free" not in commands()
    with w.db.begin() as c:
        own = c.scalar(f"SELECT MIN(id) FROM {S}.owner")
        _insert(c, "erp_system", dict(code="BEZERP", adapter="none", owner_id=own))
    assert "receive_free" in commands()


def test_first_admin_from_the_command_line(adm):
    """A new installation has no admin: the server command line (put_user) creates one without checking the caller role;
    same login and role rules as save_user, a repeated call changes the roles."""
    w = adm
    with w.db.begin() as c:
        out = put_user(c, login="prvy", name="Prvý správca", roles=["admin", "supervisor"])
    assert out["created"] and out["roles"] == ["admin", "supervisor"]
    set_pin(w.db, "prvy", "445566")
    tok = w.api.login(w.api.rf1, "prvy", "445566")
    me = w.api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
    assert "save_user" in me["commands"] and "create_location" in me["commands"]
    with w.db.begin() as c:
        assert put_user(c, login="prvy", name="Prvý", roles=["admin"])["created"] is False
        with pytest.raises(DomainError) as e:
            put_user(c, login="prvy", name="Prvý", roles=["boss"])
        assert e.value.code == "invalid_value"
        with pytest.raises(DomainError) as e:
            put_user(c, login="erp", name="ERP", roles=["admin"])
        assert e.value.code == "service_account"
