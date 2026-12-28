"""집행이 DB에 붙는 일과 바꾼 기록."""

from __future__ import annotations

from typing import Any, LiteralString

import psycopg
from psycopg.types.json import Jsonb

from automaticdb.access.job import Reason
from automaticdb.access.permission import ROLES
from automaticdb.layout import DATABASE
from automaticdb.postgres import ACCESS_ROLE, WRITER_ROLE
from automaticdb.process import say


class Refusal(Exception):
    """맡은 일을 하지 않는 까닭. 이름과, 있어야 하는 기기의 수만 웹에 돌려준다."""

    def __init__(
        self, reason: Reason, *, needed: int | None = None, where: str | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.needed = needed
        #: 여럿을 함께 맡겼을 때, 그 가운데 어느 것 때문인가.
        self.where = where


def connect(folder: str) -> psycopg.Connection:
    return psycopg.connect(
        host=folder, port=5432, dbname=DATABASE, user=ACCESS_ROLE, autocommit=True
    )


def writer(conn: psycopg.Connection) -> psycopg.Connection:
    """업무 표를 바꾸는 계정으로 같은 DB에 붙는다."""
    return psycopg.connect(
        host=conn.info.host, port=5432, dbname=DATABASE, user=WRITER_ROLE, autocommit=True
    )


def require(conn: psycopg.Connection, account_id: int, permission: str) -> None:
    """이 사람이 지금 이 권한을 갖고 있는가."""
    row = conn.execute(
        "SELECT role FROM access.account WHERE account_id = %s AND active", [account_id]
    ).fetchone()
    if row is None or permission not in ROLES[row[0]]:
        raise Refusal("not_allowed")


def fetch_one(
    conn: psycopg.Connection, statement: LiteralString, values: list[Any]
) -> tuple[Any, ...]:
    """반드시 한 줄이 나오는 문장의 답."""
    row = conn.execute(statement, values).fetchone()
    if row is None:
        raise LookupError
    return row


def has_person(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT 1 FROM access.account LIMIT 1").fetchone() is not None


def record(
    conn: psycopg.Connection, account_id: int | None, what: str, detail: dict[str, Any], told: str
) -> None:
    """바꾼 것을 기록하고, 켜 둔 화면에도 알린다."""
    conn.execute(
        "INSERT INTO access.grant_history (account_id, what, detail) VALUES (%s, %s, %s)",
        [account_id, what, Jsonb(detail)],
    )
    say(told)
