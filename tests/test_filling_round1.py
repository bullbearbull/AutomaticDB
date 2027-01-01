"""사람이 보기 전에 새 컬럼을 채우는 곳에서 찾은 버그들."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest

from automaticdb.postgres import LOADER_ROLE
from automaticdb.web.filling import _drop_twins
from tests.conftest import WEB, Server, run_python
from tests.feeding import Office, Piece

_KEEP = """
import asyncio, json, sys

import psycopg
from psycopg.types.json import Jsonb

from automaticdb.web.helper import Names
from automaticdb.web.namer import _keep

folder, role, feed_id, old, new = sys.argv[1:]


async def main():
    async with await psycopg.AsyncConnection.connect(
        host=folder, dbname="automaticdb", user=role, autocommit=True
    ) as conn:
        await conn.execute(
            "INSERT INTO load.guess (feed_id, names) VALUES (%s, %s)"
            " ON CONFLICT (feed_id) DO UPDATE SET names = excluded.names",
            [json.loads(feed_id), Jsonb(json.loads(old))],
        )
        await _keep(conn, json.loads(feed_id), Names.model_validate(json.loads(new)))
        cursor = await conn.execute(
            "SELECT names FROM load.guess WHERE feed_id = %s", [json.loads(feed_id)]
        )
        print(json.dumps((await cursor.fetchone())[0]))


asyncio.run(main())
"""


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

    def keep(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
        # 리눅스의 전용 계정 시험에서는 화면 계정만 `loader`로 붙을 수 있다.
        answer = run_python(
            WEB,
            _KEEP,
            str(office.server.home / "run"),
            LOADER_ROLE,
            json.dumps(feed_id),
            json.dumps(old),
            json.dumps(new),
        )
        assert answer.returncode == 0, answer.stderr
        return cast("dict[str, Any]", json.loads(answer.stdout))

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
    got = keep(first, later)
    assert (got["label"], got["row_meaning"]) == ("지은 표 이름", "기록 한 건")
    assert got["columns"] == {"emp_nm": {"label": "직원 이름", "personal": True}}

    # 먼저 지은 이름이 있으면 뒤의 답으로 바꾸지 않는다.
    kept = keep(
        {"label": "먼저 지은 이름", "row_meaning": "먼저 뜻", "columns": {}},
        {**later, "label": "나중 표 이름", "row_meaning": "나중 뜻"},
    )
    assert (kept["label"], kept["row_meaning"]) == ("먼저 지은 이름", "먼저 뜻")
