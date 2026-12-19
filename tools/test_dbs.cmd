@echo off
rem Test databases for pytest (tests\dbs.py): PostgreSQL 17 on 55432, SQL Server 2022 on 51433, MariaDB 10.11 on 53306.
rem The containers keep running; the tests create the database stowmesh_test anew every time.
docker start stowmesh-pg >NUL 2>&1 || docker run -d --name stowmesh-pg -e POSTGRES_PASSWORD=stowmesh -p 127.0.0.1:55432:5432 postgres:17-alpine
docker start stowmesh-mssql >NUL 2>&1 || docker run -d --name stowmesh-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD=Stowmesh_Test_2026 -e MSSQL_PID=Developer -p 127.0.0.1:51433:1433 mcr.microsoft.com/mssql/server:2022-latest
docker start stowmesh-mariadb >NUL 2>&1 || docker run -d --name stowmesh-mariadb -e MARIADB_ROOT_PASSWORD=stowmesh -p 127.0.0.1:53306:3306 mariadb:10.11 --character-set-server=utf8mb4 --collation-server=utf8mb4_bin
