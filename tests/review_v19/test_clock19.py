from datetime import date
from stowmesh import core
from tests.conftest import world
from tests.test_issues import iss, test_reserved_stock_is_not_issued as run_case

def test_reserved_stock_fixture_survives_2029(iss, monkeypatch):
    monkeypatch.setattr(core, "local_today", lambda *args, **kw: date(2029, 1, 2))
    run_case(iss)
