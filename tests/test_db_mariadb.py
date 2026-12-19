"""MariaDB driver (stowmesh/db.py) without the Stowmesh schema: parameters, UTC time, schema = database, errors."""
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stowmesh.db import (MY, IntegrityError, is_data_error, is_retryable, is_unique_violation, my_statements)
from tests.dbs import fresh_db


@pytest.fixture(scope="module")
def db():
    d = fresh_db(MY, db="sm_driver")
    with d.begin() as c:
        c.execute("CREATE TABLE stowmesh.t (id INT PRIMARY KEY, code VARCHAR(5) NOT NULL UNIQUE, "
                  "qty DECIMAL(18,3) NOT NULL CHECK (qty >= 0), at TIMESTAMP(6) NULL)")
    yield d
    d.close()


@pytest.mark.parametrize("text", ["%d1", "%s1 a %d2", "100%", "a%%b", "it's", "čšž"])
def test_values_stay_intact(db, text):
    with db.connect() as c:
        assert c.scalar("SELECT %(t)s", {"t": text}) == text
        assert c.scalar("SELECT CASE WHEN %(t)s LIKE %(p)s THEN 1 ELSE 0 END",
                        {"t": text, "p": "%" + text[-1] + "%"}) == 1


@pytest.mark.parametrize("tz", [timezone.utc, timezone(timedelta(hours=1)), None])
def test_time_is_utc_with_microseconds(db, tz):
    v = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=tz)
    with db.begin() as c:
        c.execute("DELETE FROM stowmesh.t")
        c.execute("INSERT INTO stowmesh.t (id, code, qty, at) VALUES (1, 'A', 1, %(v)s)", {"v": v})
        got = c.scalar("SELECT at FROM stowmesh.t WHERE id = 1")
    assert got.tzinfo == timezone.utc
    assert got == (v if tz else v.replace(tzinfo=timezone.utc))


def test_session(db):
    with db.connect() as c:
        r = c.one("SELECT @@session.time_zone AS tz, @@session.tx_isolation AS iso, 'a' || 'b' AS cat, "
                  "\"qty\" AS q FROM (SELECT 1 AS qty) x")
    assert (r.tz, r.iso, r.cat, r.q) == ("+00:00", "READ-COMMITTED", "ab", 1)


def test_decimal_and_uuid_params(db):
    u = uuid.uuid4()
    with db.connect() as c:
        assert c.scalar("SELECT %(d)s + 0", {"d": Decimal("1.250")}) == Decimal("1.250")
        assert c.scalar("SELECT %(u)s", {"u": u}) == str(u)


def test_schema_is_the_database(db):
    """„stowmesh.“ in text = the connection's database (named differently on hosting); parameter values stay."""
    with db.connect() as c:
        assert c.scalar("SELECT DATABASE()") == "sm_driver"
        assert c.scalar("SELECT COUNT(*) FROM stowmesh.t WHERE %(x)s = 'stowmesh.t'", {"x": "stowmesh.t"}) is not None
        assert c.column("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()") == ["t"]


def test_errors(db):
    with db.begin() as c:
        c.execute("DELETE FROM stowmesh.t")
        c.execute("INSERT INTO stowmesh.t (id, code, qty) VALUES (1, 'A', 1)")
    for sql, unique in (("INSERT INTO stowmesh.t (id, code, qty) VALUES (2, 'A', 1)", True),
                        ("INSERT INTO stowmesh.t (id, code, qty) VALUES (3, 'B', -1)", False),
                        ("INSERT INTO stowmesh.t (id, code, qty) VALUES (4, NULL, 1)", False)):
        with pytest.raises(IntegrityError) as e, db.begin() as c:
            c.execute(sql)
        assert is_unique_violation(e.value) is unique
        assert is_retryable(e.value) is unique
        assert is_data_error(e.value) is not unique
    for sql in ("INSERT INTO stowmesh.t (id, code, qty) VALUES (5, 'TOOLONG', 1)",
                "INSERT INTO stowmesh.t (id, code, qty) VALUES (6, 'C', 'x')"):
        with pytest.raises(Exception) as e, db.begin() as c:
            c.execute(sql)
        assert is_data_error(e.value) and not is_retryable(e.value)


def test_deadlock_is_retryable(db):
    with db.begin() as c:
        c.execute("DELETE FROM stowmesh.t")
        c.execute("INSERT INTO stowmesh.t (id, code, qty) VALUES (1, 'A', 1), (2, 'B', 1)")
    barrier, errors = threading.Barrier(2), []

    def worker(first, second):
        try:
            with db.begin() as c:
                c.execute("UPDATE stowmesh.t SET qty = qty + 1 WHERE id = %(i)s", {"i": first})
                barrier.wait(5)
                c.execute("UPDATE stowmesh.t SET qty = qty + 1 WHERE id = %(i)s", {"i": second})
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=worker, args=a) for a in ((1, 2), (2, 1))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert len(errors) == 1 and is_retryable(errors[0]), errors


def test_snapshot_reads_one_state(db):
    with db.begin() as c:
        c.execute("DELETE FROM stowmesh.t")
        c.execute("INSERT INTO stowmesh.t (id, code, qty) VALUES (1, 'A', 1)")
    with db.begin(snapshot=True) as c:
        assert c.scalar("SELECT qty FROM stowmesh.t WHERE id = 1") == 1
        with db.begin() as other:
            other.execute("UPDATE stowmesh.t SET qty = 5 WHERE id = 1")
        assert c.scalar("SELECT qty FROM stowmesh.t WHERE id = 1") == 1
    with db.begin() as c:
        assert c.scalar("SELECT qty FROM stowmesh.t WHERE id = 1") == 5
        assert c.scalar("SELECT @@session.tx_isolation") == "READ-COMMITTED"


def test_script_statements():
    text = """-- comment;
CREATE TABLE a (x INT);
INSERT INTO a VALUES ('x;y');
DELIMITER //
CREATE TRIGGER a_t BEFORE UPDATE ON a FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'no';
END//
DELIMITER ;
-- end
"""
    st = my_statements(text)
    assert len(st) == 3
    assert st[1].endswith("'x;y')")
    assert st[2].startswith("CREATE TRIGGER") and st[2].endswith("END")


def test_script_runs(db):
    with db.begin() as c:
        c.script("CREATE TABLE stowmesh.s (x INT);\nDELIMITER //\nCREATE TRIGGER s_t BEFORE UPDATE ON stowmesh.s "
                 "FOR EACH ROW\nBEGIN\n  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'nemenné';\nEND//\nDELIMITER ;\n"
                 "INSERT INTO stowmesh.s VALUES (1);\n")
    with pytest.raises(Exception, match="nemenné"), db.begin() as c:
        c.execute("UPDATE stowmesh.s SET x = 2")
