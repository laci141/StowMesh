"""STOWMESH_SQL_LOG=1 logs every statement once, any other value leaves the log off (docs/deployment.md)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CODE = ("import logging; logging.basicConfig(level=logging.INFO); import stowmesh.db as d; "
        "d.log.info('[x] SELECT 1 | %r', {'p': 1})")


@pytest.mark.parametrize("value, times", [(None, 0), ("", 0), ("0", 0), ("1", 1)])
def test_statements_are_logged_only_with_1(value, times):
    env = {k: v for k, v in os.environ.items() if k != "STOWMESH_SQL_LOG"}
    if value is not None:
        env["STOWMESH_SQL_LOG"] = value
    r = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert (r.stdout + r.stderr).count("SELECT 1") == times
