"""The one upgrade command over the database of the release the pilot runs (a131abb, review v20 chapter C): the schema is
then the same as of a new installation — columns with their types, constraints with their text, indexes, transitions."""
import gzip
import re
from pathlib import Path

import pytest

from stowmesh import ddl, schema_state
from stowmesh.db import MS, MY, PG
from tests.conftest import DIALECTS
from tests.dbs import fresh_db

OLD = Path(__file__).resolve().parent / "old_schema"
NAME = {PG: "pg", MS: "mssql", MY: "mariadb"}
TYPES = {
    PG: "SELECT table_name AS t, column_name AS c, data_type AS d, COALESCE(character_maximum_length, numeric_precision, 0) "
        "AS n, is_nullable AS u, column_default AS f FROM information_schema.columns WHERE table_schema = 'stowmesh'",
    MY: "SELECT table_name AS t, column_name AS c, column_type AS d, 0 AS n, is_nullable AS u, column_default AS f "
        "FROM information_schema.columns WHERE table_schema = DATABASE()",
}
TYPES[MS] = TYPES[PG]


def _state(db):
    with db.connect() as c:
        columns = {(r.t, r.c): (r.d, r.n, r.u, re.sub(r'"sm_upgrade_\w+"\.', '', str(r.f)))
                   for r in c.all(TYPES[db.dialect])}
        checks = {r.k: r.d for r in c.all(schema_state.CHECKS[db.dialect])}
        return {"columns": columns, "checks": checks, "constraints": set(c.column(schema_state.CONSTRAINTS[db.dialect])),
                "indexes": set(c.column(schema_state.INDEXES[db.dialect])), "transitions": schema_state._moves(c)}


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_database_of_the_pilot_becomes_a_new_one(dialect, monkeypatch, tmp_path):
    new = fresh_db(dialect, "sm_upgrade_new")
    try:
        ddl.install(new)
        want = _state(new)
    finally:
        new.close()
    old = fresh_db(dialect, "sm_upgrade_old")
    try:
        file = tmp_path / "old.sql"
        file.write_bytes(gzip.decompress((OLD / f"a131abb.{NAME[dialect]}.sql.gz").read_bytes()))
        with monkeypatch.context() as m:
            m.setitem(ddl.FILES, dialect, file)
            ddl.install(old)
        assert schema_state.missing(old)                        # the server would not start on it
        assert schema_state.upgrade_all(old)
        assert schema_state.missing(old) == [] and schema_state.upgrade_all(old) == []
        got = _state(old)
        for part, w in want.items():
            g = got[part]
            if isinstance(w, dict):
                assert {k: (g.get(k), w.get(k)) for k in {*g, *w} if g.get(k) != w.get(k)} == {}, part
            else:
                assert g ^ w == set(), part
    finally:
        old.close()
