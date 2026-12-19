"""The SQL Server of the run is the one the job is for (review v17 N1): the SQL Server 2017 job sets
STOWMESH_MSSQL_EXPECT_MAJOR=14, so a run that silently went to another server fails instead of passing as 2017."""
import os

import pytest

from tests.dbs import mssql_server


@pytest.mark.skipif(not os.environ.get("STOWMESH_MSSQL_EXPECT_MAJOR"), reason="no SQL Server version is required")
def test_mssql_server_is_the_expected_version():
    major, version, collation = mssql_server()
    assert major == int(os.environ["STOWMESH_MSSQL_EXPECT_MAJOR"]), (version, collation)


def test_mssql_server_answers_version_and_collation():
    major, version, collation = mssql_server()
    assert major >= 14 and version.startswith(f"{major}.") and collation
