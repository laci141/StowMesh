"""SQL Server: parameterized statements go through sp_executesql — one plan for all values, literal values in the text
stay literal (partial indexes with qty > 0)."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stowmesh.db import MS, MY, _ms_parameterized


def test_text_and_declarations():
    sql, params = _ms_parameterized(
        "SELECT 1 WHERE 'a%%' LIKE %(p)s AND x = %(i)s AND y = %(i)s AND z > 0 AND q = %(q)s AND n = %(n)s",
        {"p": "it's", "i": 5, "q": Decimal("1.5"), "n": None})
    assert params is None
    assert sql == ("EXEC sp_executesql N'SELECT 1 WHERE ''a%'' LIKE @p AND x = @i AND y = @i AND z > 0 "
                   "AND q = @q AND n = NULL', N'@p NVARCHAR(4000), @i BIGINT, @q DECIMAL(28,6)', "
                   "@p = N'it''s', @i = 5, @q = 1.5")


def test_only_untyped_values_stay_in_text():
    assert _ms_parameterized("SELECT %(n)s, '100%%'", {"n": None}) == ("SELECT NULL, '100%'", None)


@pytest.mark.parametrize("text", ["%d1", "%s1 a %d2", "100%", "a%%b"])
def test_percent_in_values_stays_intact(world, text):
    """A value with %s/%d must not change (pymssql with params=None inserted NULL instead of %d)."""
    with world.db.connect() as c:
        assert c.scalar("SELECT %(t)s", {"t": text}) == text
        assert c.scalar("SELECT CASE WHEN %(t)s LIKE %(p)s THEN 1 ELSE 0 END",
                        {"t": text, "p": "%" + text[-1] + "%"}) == 1


@pytest.mark.parametrize("tz", [timezone.utc, timezone(timedelta(hours=1)), None])
def test_datetime_keeps_microseconds(world, tz):
    """With UTC (and no tzinfo) pymssql cut microseconds and offset: a time from SYSDATETIMEOFFSET() sent back as
    a parameter was a fraction of a ms before the preceding event and the query „occurred_at <= now“ missed it."""
    v = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=tz)
    with world.db.connect() as c:
        # MariaDB: the parameter is untyped text — only the column or a CAST turns it into a time
        got = c.scalar("SELECT CAST(%(v)s AS DATETIME(6))" if world.dialect == MY else "SELECT %(v)s", {"v": v})
    assert (got if tz else got.replace(tzinfo=None)) == v


def test_one_plan_for_all_values(world):
    if world.dialect != MS:
        pytest.skip("iba SQL Server")
    mark = uuid.uuid4().hex
    sql = f"SELECT /* {mark} */ id FROM stowmesh.stock WHERE item_id = %(item)s AND qty > 0"
    with world.db.connect() as c:
        for item in (1, 2, 3, 4):
            c.all(sql, {"item": item})
        plans = c.column("SELECT cp.usecounts FROM sys.dm_exec_cached_plans cp "
                         "CROSS APPLY sys.dm_exec_sql_text(cp.plan_handle) t "
                         "WHERE t.text LIKE %(m)s AND t.text NOT LIKE %(self)s",
                         {"m": f"%{mark}%", "self": "%dm_exec_cached_plans%"})
    assert plans == [4]
