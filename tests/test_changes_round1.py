"""업무 표 변경 기록과 숨긴 항목 조회. DB 없이 가짜 연결로 본다."""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any, Self

import pytest
from fastapi.responses import JSONResponse

from automaticdb.web import changes

Captured = list[tuple[str, list[Any]]]
Answers = list[list[dict[str, Any]]]


class _Cursor:
    def __init__(self, captured: Captured, answers: Answers) -> None:
        self._captured = captured
        self._answers = answers

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: bytes, values: list[Any]) -> None:
        self._captured.append((statement.decode(), values))

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._answers.pop(0) if self._answers else []


class _Connection:
    def __init__(self, captured: Captured, answers: Answers) -> None:
        self._captured = captured
        self._answers = answers

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def cursor(self, row_factory: Any = None) -> _Cursor:
        return _Cursor(self._captured, self._answers)


class _Loader:
    def __init__(self, captured: Captured, answers: Answers) -> None:
        self._captured = captured
        self._answers = answers

    def connection(self) -> _Connection:
        return _Connection(self._captured, self._answers)


class _Person:
    def require(self, permission: str) -> None:
        return None


def _ask(
    monkeypatch: pytest.MonkeyPatch, answers: Answers, call: Any
) -> tuple[Captured, dict[str, Any]]:
    captured: Captured = []
    services = SimpleNamespace(loader=_Loader(captured, answers))
    monkeypatch.setattr(changes, "services", lambda request: services)
    request = SimpleNamespace(state=SimpleNamespace(request_id="req_test"))
    response: JSONResponse = asyncio.run(call(request, _Person()))
    return captured, json.loads(bytes(response.body))


def _sql(captured: Captured, at: int = 0) -> str:
    return " ".join(captured[at][0].split())


def test_history_follows_a_renamed_table(monkeypatch: pytest.MonkeyPatch) -> None:
    # 이름을 바꾸기 전의 기록은 옛 이름으로 적혀 있다. 새 이름으로 물어도 함께 나와야 한다.
    renamed = [{"was": "orders_old", "change_id": 10}]
    history = [{"change_id": 11, "what": "table.rename"}, {"change_id": 3, "what": "table.create"}]
    captured, answer = _ask(
        monkeypatch,
        [renamed, [], history],
        lambda req, person: changes.list_changes(req, person, table="orders_new"),
    )
    assert answer["data"] == {"changes": history}
    # 옛 이름은 이름을 바꾼 기록보다 앞의 것만 본다.
    assert captured[-1][1] == ["orders_new", None, None, "orders_old", 10, 10, 200]


def test_number_systems_lists_only_systems_still_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 가리키는 컬럼이 없어진 체계는 옛 표 이름만 남아 있어 다시 고를 이유가 없다.
    captured, answer = _ask(monkeypatch, [[]], changes.list_number_systems)
    sql = _sql(captured).lower()
    assert answer["data"] == {"number_systems": []}
    assert re.search(r"where exists \(\s*select 1 from catalog\.column_entry", sql)
