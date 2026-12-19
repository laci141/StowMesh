"""SQL Server 2017 is the oldest supported version: neither the schema nor SQL in code may use functions from 2019+.

CI runs on SQL Server 2022, which accepts them — the error would only show up on a 2017 server (when installing the
schema or only at query time). If a new function is really needed only for PostgreSQL, put it in a dialect branch
"""
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NEWER = re.compile(
    r"\b(GREATEST|LEAST|JSON_OBJECT|JSON_ARRAY|JSON_PATH_EXISTS|DATETRUNC|DATE_BUCKET|GENERATE_SERIES"
    r"|APPROX_COUNT_DISTINCT|APPROX_PERCENTILE_(?:CONT|DISC))\s*\("
    r"|\bOPTIMIZE_FOR_SEQUENTIAL_KEY\b"
    r"|\bIS\s+(?:NOT\s+)?DISTINCT\s+FROM\b"
    r"|\bISJSON\s*\(\s*[^(),]*,"                 # ISJSON(x, OBJECT) — 2022
    r"|\b[LR]TRIM\s*\(\s*[^(),]*,"               # LTRIM(x, znaky) — 2022
    r"|_UTF8\b",                                 # UTF-8 collations — 2019
    re.IGNORECASE)


def _files():
    out = [os.path.join(ROOT, "design", "schema.mssql.sql")]
    for pattern in ("stowmesh/**/*.py", "tools/*.py", "adapters/**/*.py"):
        out += glob.glob(os.path.join(ROOT, pattern), recursive=True)
    return out


def test_no_sql_server_2019_features():
    found = []
    for path in _files():
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if NEWER.search(line):
                    found.append(f"{os.path.relpath(path, ROOT)}:{n}: {line.strip()[:120]}")
    assert found == []


def test_pattern_catches_newer_features():
    for sql in ("SELECT GREATEST(a, b)", "a IS DISTINCT FROM b", "ISJSON(x, OBJECT)", "LTRIM(x, '0')",
                "COLLATE Latin1_General_100_CI_AS_SC_UTF8", "DATETRUNC(day, d)"):
        assert NEWER.search(sql), sql
    for sql in ("ISJSON(x) = 1", "LTRIM(TRANSLATE(x, CHAR(9), ' '))", "TRIM(x)",
                "STRING_AGG(x, ',')", "greatest_qty", "max_least"):
        assert not NEWER.search(sql), sql
