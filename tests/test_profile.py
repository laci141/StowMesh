"""B4 (review v19 #2, Z99): the profile of a warehouse (workshop / distribution) changes only the defaults of other
settings — a value set by hand wins, reset_setting goes back to the default of the profile, keep=True takes a profile
without changing anything, the scanner learns only the settings (batch_move, commands without lend)."""
import re

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.core import DEFAULTS, PROFILES, S, DomainError, setting
from stowmesh.domain import _insert
from stowmesh.waves import SETTINGS
from tests.test_web import Web


def _all(w):
    with w.db.connect() as c:
        return {n: setting(c, w.wh, n) for n in SETTINGS}


def _own(w):
    with w.db.connect() as c:
        return {r.name: r.value for r in c.all(f"SELECT name, value FROM {S}.setting WHERE warehouse_id = %(w)s",
                                                {"w": w.wh})}


def _set(w, name, value, **kw):
    return w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name=name, value=value, **kw)


def _reset(w, name):
    return w.do("reset_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name=name)


@pytest.fixture
def clean(world):
    """Each test starts without a profile and without the settings it sets by hand."""
    w = world
    before = _own(w)
    yield w
    with w.db.begin() as c:
        c.execute(f"DELETE FROM {S}.setting WHERE warehouse_id = %(w)s", {"w": w.wh})
        for n, v in before.items():
            _insert(c, "setting", dict(warehouse_id=w.wh, name=n, value=v), returning=False)


def test_both_profiles_give_every_setting_they_name_a_valid_value():
    assert set(PROFILES) == {"workshop", "distribution"}
    names = {n for p in PROFILES.values() for n in p}
    for p in PROFILES.values():
        assert set(p) == names                                   # each profile says something about each of them
    assert "profile" not in names and names <= set(SETTINGS) <= set(DEFAULTS)
    for name in names:
        assert len({p[name] for p in PROFILES.values()}) == 2, name   # a row the same in both says nothing
        for p in PROFILES.values():
            assert SETTINGS[name](p[name]) == p[name], name
    # the profile of the workshop is the defaults except a label on every piece and no hold of a suggested place
    assert {n for n, v in PROFILES["workshop"].items() if DEFAULTS[n] != v} == {"putaway_reserve_min", "tags_enabled"}


def test_a_profile_changes_only_defaults_and_a_value_by_hand_wins(clean):
    w = clean
    _set(w, "issue_unannounced", "1")                           # set by hand before the profile
    assert _set(w, "profile", "distribution")["kept"] == []
    got = _all(w)
    for n, v in PROFILES["distribution"].items():
        assert got[n] == ("1" if n == "issue_unannounced" else v), n
    for n in ("pick_assign", "abc_days", "abc_split", "offline_max_steps", "offline_max_hours"):
        assert got[n] == DEFAULTS[n], n                         # not in the profile (Z99: same for every warehouse)
    assert _own(w)["profile"] == "distribution" and "tags_enabled" not in _own(w)

    assert _reset(w, "issue_unannounced")["value"] == "0"        # back to the profile, not to core.DEFAULTS
    assert _all(w)["issue_unannounced"] == "0" and "issue_unannounced" not in _own(w)
    _set(w, "profile", "workshop")
    assert _all(w)["putaway_reserve_min"] == "0" and _all(w)["batch_move"] == "items"
    assert _reset(w, "profile")["value"] == ""
    own, got = _own(w), _all(w)
    assert all(got[n] == own.get(n, DEFAULTS[n]) for n in SETTINGS)      # no profile: core.DEFAULTS again

    with w.db.connect() as c:                                   # every change is in the history with what it was
        p = [r.payload for r in c.all(f"SELECT payload FROM {S}.event_log WHERE event_type = 'setting' ORDER BY id")]
    assert any('"reset": true' in x and '"issue_unannounced"' in x for x in p)
    with pytest.raises(DomainError) as e:
        _set(w, "profile", "warehouse")
    assert e.value.code == "bad_setting"


def test_keep_takes_a_profile_without_changing_what_the_warehouse_does(clean):
    """Dielňa: an existing warehouse takes the profile workshop and behaves the same — each value the profile would
    change is written by hand first."""
    w = clean
    before = _all(w)
    r = _set(w, "profile", "workshop", keep=True)
    assert r["kept"] == ["putaway_reserve_min", "tags_enabled"]
    assert _all(w) == {**before, "profile": "workshop"}
    assert _own(w)["putaway_reserve_min"] == DEFAULTS["putaway_reserve_min"]
    r = _set(w, "profile", "distribution", keep=True)                # the values kept by hand stay, the rest is kept too
    assert sorted(r["kept"]) == sorted(set(PROFILES["distribution"]) - {"putaway_reserve_min", "tags_enabled"})
    assert _all(w) == {**before, "profile": "distribution"}


def test_a_profile_allowing_only_a_receiving_place_checks_the_receipt_location(clean):
    w = clean
    _set(w, "receipt_location", "A-01")                         # a shelf place, allowed without a profile
    with pytest.raises(DomainError) as e:
        _set(w, "profile", "distribution")
    assert e.value.code == "bad_setting" and "receipt_location_shelf" in str(e.value)
    assert _all(w)["profile"] == "" and _all(w)["receipt_location"] == "A-01"     # rolled back
    with pytest.raises(DomainError):
        _set(w, "receipt_location_shelf", "0")
    assert _set(w, "profile", "distribution", keep=True)["kept"]  # keeps receipt_location_shelf = 1 by hand
    with pytest.raises(DomainError):
        _reset(w, "receipt_location_shelf")                      # the profile's 0 would not fit
    _set(w, "receipt_location", "PRIJEM")
    _reset(w, "receipt_location_shelf")
    with pytest.raises(DomainError):
        _set(w, "receipt_location", "A-02")
    assert _all(w)["receipt_location"] == "PRIJEM"


def test_loans_switched_off_and_what_the_scanner_learns(clean):
    w = clean
    with w.db.begin() as c:
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role = 'lender'", {"u": w.worker}):
            _insert(c, "user_role", dict(user_id=w.worker, role="lender"), returning=False)
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")

    tok = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                      headers={"Authorization": f"Bearer {device}"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}

    def me():
        return client.get("/v1/auth/me", headers=h).json()

    m = me()
    assert m["batch_move"] == "items" and "lend" in m["commands"] and "return_loan" in m["commands"]
    _set(w, "profile", "distribution")
    m = me()
    assert m["batch_move"] == "tags" and "lend" not in m["commands"] and "upsert_borrower" not in m["commands"]
    assert "return_loan" in m["commands"]                        # a loan made before still comes back
    with pytest.raises(DomainError) as e:
        w.do("lend", ctx=w.boss_ctx, location_id=w.a1, item_id=w.x, qty=1, ident="P-1", name="Jana Testová")
    assert e.value.code == "loans_off"
    _set(w, "batch_move", "off")
    assert me()["batch_move"] == "off"
    rows = {r["name"]: r for r in client.get("/v1/settings", params={"warehouse_id": w.wh}, headers=h).json()["rows"]}
    assert rows["loans_enabled"]["from_profile"] and rows["loans_enabled"]["value"] == "0"   # where a value comes from
    assert rows["batch_move"]["set"] and not rows["batch_move"]["from_profile"]
    assert rows["pick_assign"]["default"] == DEFAULTS["pick_assign"] and not rows["pick_assign"]["from_profile"]


def test_the_web_shows_from_the_profile_by_hand_and_resets(clean):
    w = clean
    web = getattr(w, "web", None) or Web(w)
    w.web = web
    c = web.client()
    assert web.login(c, "web_kancel", "246810").status_code == 303
    _set(w, "profile", "distribution")
    _set(w, "tags_enabled", "1")
    page = c.get(f"/web/settings?warehouse={w.wh}").text

    def row(name):
        return re.search(rf'<tr id="s-{name}".*?</tr>', page, re.S).group(0)

    assert "z profilu" in row("loans_enabled") and "zadané ručne" not in row("loans_enabled")
    assert "zadané ručne" in row("tags_enabled") and 'name="reset"' in row("tags_enabled")
    assert "predvolené" in row("pick_assign") and "z profilu" not in row("pick_assign")
    assert "ponechať terajšie hodnoty" in row("profile") and "Profil skladu" in row("profile")
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', page).group(1)
    r = c.post("/web/settings", data={"csrf": c.cookies.get("sm_csrf"), "step": step, "warehouse": str(w.wh),
                                      "name": "tags_enabled", "reset": "1"})
    assert r.status_code == 303
    assert _all(w)["tags_enabled"] == "0" and "tags_enabled" not in _own(w)
    page = c.get(f"/web/settings?warehouse={w.wh}").text
    step = re.search(r'name="step" value="([0-9a-f-]{36})"', page).group(1)
    r = c.post("/web/settings", data={"csrf": c.cookies.get("sm_csrf"), "step": step, "warehouse": str(w.wh),
                                      "name": "profile", "value": "workshop", "keep": "1"})
    assert r.status_code == 303 and _all(w)["profile"] == "workshop" and _all(w)["tags_enabled"] == "0"
