"""사람이 보기 전에 새 컬럼을 채우는 곳에서 찾은 버그들."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any, cast

import psycopg
import pytest
from psycopg.types.json import Jsonb

from automaticdb.postgres import LOADER_ROLE
from automaticdb.web.filling import _drop_twins
from automaticdb.web.helper import Names
from automaticdb.web.namer import _keep
from tests.conftest import Server
from tests.feeding import Office, Piece


def _column(name: str, source: str, label: str | None, by: str | None = None) -> dict[str, Any]:
    """물어 둔 컬럼 하나와, 미리 채워 둔 이름."""
    filled: dict[str, Any] = {"label": label, "from": {} if by is None else {"label": by}}
    return {"name": name, "source": source, "filled": filled}


def _feed(columns: list[dict[str, Any]]) -> dict[str, Any]:
    return {"table": None, "table_hidden": None, "labels": [], "proposal": {"columns": columns}}


def test_a_name_that_looks_the_same_on_screen_is_not_used() -> None:
    feed = _feed(
        [
            _column("emp_nm", "emp_nm", "직원 이름", "ai"),
            _column("who", "who", "직원  이름", "sender"),
        ]
    )
    _drop_twins(feed)
    first = feed["proposal"]["columns"][0]["filled"]
    assert first["label"] is None
    assert "label" not in first["from"]


def test_a_name_equal_to_what_an_unnamed_column_shows_is_not_used() -> None:
    # 이름이 없는 컬럼은 화면에 보내온 이름이 대신 적힌다.
    feed = _feed(
        [
            _column("emp_nm", "emp_nm", None),
            _column("who", "who", "emp_nm", "ai"),
        ]
    )
    _drop_twins(feed)
    second = feed["proposal"]["columns"][1]["filled"]
    assert second["label"] is None


@pytest.fixture(scope="module")
def office(new_server: Callable[[], Server]) -> Iterator[Office]:
    yield Office(new_server())


def test_a_later_answer_fills_in_a_name_left_empty(office: Office) -> None:
    program = office.program("round1_fill")
    program.one(Piece("round1_fill", ["no", "emp_nm"], [["1", "가"]], ["no"]))
    feed_id = office.feed("round1_fill")["feed_id"]

    async def keep(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
        conn = await psycopg.AsyncConnection.connect(
            host=str(office.server.home / "run"),
            dbname="automaticdb",
            user=LOADER_ROLE,
            autocommit=True,
        )
        try:
            await conn.execute(
                "INSERT INTO load.guess (feed_id, names) VALUES (%s, %s)"
                " ON CONFLICT (feed_id) DO UPDATE SET names = excluded.names",
                [feed_id, Jsonb(old)],
            )
            await _keep(conn, feed_id, Names.model_validate(new))
            cursor = await conn.execute(
                "SELECT names FROM load.guess WHERE feed_id = %s", [feed_id]
            )
            row = await cursor.fetchone()
            assert row is not None
            return cast("dict[str, Any]", row[0])
        finally:
            await conn.close()

    first = {
        "label": None,
        "row_meaning": "",
        "columns": {"emp_nm": {"label": None, "personal": False}},
    }
    later = {
        "label": "지은 표 이름",
        "row_meaning": "기록 한 건",
        "columns": {"emp_nm": {"label": "직원 이름", "personal": True}},
    }
    got = asyncio.run(keep(first, later))
    assert (got["label"], got["row_meaning"]) == ("지은 표 이름", "기록 한 건")
    assert got["columns"] == {"emp_nm": {"label": "직원 이름", "personal": True}}

    # 먼저 지은 이름이 있으면 뒤의 답으로 바꾸지 않는다.
    kept = asyncio.run(
        keep(
            {"label": "먼저 지은 이름", "row_meaning": "먼저 뜻", "columns": {}},
            {**later, "label": "나중 표 이름", "row_meaning": "나중 뜻"},
        )
    )
    assert (kept["label"], kept["row_meaning"]) == ("먼저 지은 이름", "먼저 뜻")
