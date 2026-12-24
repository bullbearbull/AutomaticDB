"""미들웨어를 거치지 않고 DB에 닿는 길이 없는가."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from automaticdb.layout import DB_ACCOUNT, KEEPER_ACCOUNT, WEB_ACCOUNT, current_account
from automaticdb.postgres import ADMIN_ROLE, READER_ROLE, WRITER_ROLE
from tests.conftest import DEDICATED, KEEPER, WEB, Server, as_account, run_python


def test_the_server_does_not_listen_on_the_network(server: Server) -> None:
    answer = as_account(server, WEB, READER_ROLE, "SHOW listen_addresses")
    assert (answer.returncode, answer.stdout) == (0, "\n"), answer.stderr


_TRY_ALL = """
import sys, psycopg
folder, databases, roles = sys.argv[1:]
for database in databases.split(","):
    for role in roles.split(","):
        try:
            psycopg.connect(host=folder, dbname=database, user=role).close()
        except psycopg.OperationalError:
            continue
        print(database, role)
"""


@pytest.mark.parametrize(
    "account",
    ["root", "nobody", DB_ACCOUNT, WEB_ACCOUNT, KEEPER_ACCOUNT]
    if DEDICATED
    else [current_account()],
)
def test_only_the_middleware_can_connect(server: Server, account: str) -> None:
    databases = "automaticdb,postgres,template1"
    roles = ",".join([READER_ROLE, WRITER_ROLE, ADMIN_ROLE, "postgres", "root"])
    answer = run_python(account, _TRY_ALL, str(server.home / "run"), databases, roles)
    assert answer.returncode == 0, answer.stderr
    allowed = {(WEB, f"automaticdb {READER_ROLE}"), (KEEPER, f"automaticdb {WRITER_ROLE}")}
    assert set(answer.stdout.splitlines()) == {what for who, what in allowed if who == account}


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO business.sample_supplier VALUES (9, 'x', 'x')",
        "UPDATE business.sample_supplier SET supplier_name = 'x'",
        "DELETE FROM business.sample_supplier",
        "DROP TABLE business.sample_supplier",
        "CREATE TABLE business.x (a int)",
        "CREATE TABLE public.x (a int)",
        "CREATE TEMP TABLE x (a int)",
        "CREATE SCHEMA x",
        "UPDATE catalog.column_entry SET sensitivity = 'L0'",
        "SET ROLE schema_writer",
        "SET ROLE automaticdb_admin",
        "ALTER ROLE internal_reader SUPERUSER",
        "SELECT pg_read_file('PG_VERSION')",
        "SELECT rolpassword FROM pg_authid",
        "COPY (SELECT 1) TO PROGRAM 'true'",
        "COPY business.sample_supplier TO '/tmp/adb-copy'",
    ],
)
def test_the_web_can_only_read(server: Server, statement: str) -> None:
    # 읽기 전용 설정을 꺼도 권한이 없어야 한다.
    answer = as_account(
        server, WEB, READER_ROLE, "SET default_transaction_read_only = off", statement
    )
    assert answer.returncode != 0
    denied = ("InsufficientPrivilege", "InvalidSchemaName")
    assert any(name in answer.stderr for name in denied), answer.stderr


@pytest.mark.parametrize(
    "statement",
    [
        "SET ROLE automaticdb_admin",
        "ALTER ROLE schema_writer SUPERUSER",
        "DELETE FROM catalog.schema_migration",
        "SELECT pg_read_file('PG_VERSION')",
        "COPY (SELECT 1) TO PROGRAM 'true'",
        "CREATE SCHEMA x",
        "CREATE FUNCTION business.f() RETURNS int LANGUAGE c AS 'x', 'y'",
    ],
)
def test_the_keeper_is_not_an_administrator(server: Server, statement: str) -> None:
    answer = as_account(server, KEEPER, WRITER_ROLE, statement)
    assert answer.returncode != 0
    assert "InsufficientPrivilege" in answer.stderr, answer.stderr


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_folders_are_closed_to_others(server: Server) -> None:
    assert _mode(server.home / "postgres") == 0o700
    assert _mode(server.home / "postgres" / "data") == 0o700
    assert _mode(server.home / "postgres" / "hba.conf") == 0o600
    assert _mode(server.home / "supervisor.json") == 0o600
    if not DEDICATED:
        assert _mode(server.home / "run") == 0o700


@pytest.mark.skipif(not DEDICATED, reason="전용 계정 방식에만 있는 경계다")
@pytest.mark.parametrize("account", ["nobody", WEB_ACCOUNT, KEEPER_ACCOUNT])
def test_other_accounts_cannot_read_the_data_folder(server: Server, account: str) -> None:
    answer = subprocess.run(
        ["ls", str(server.home / "postgres")],
        user=account,
        extra_groups=[],
        capture_output=True,
        check=False,
    )
    assert answer.returncode != 0
