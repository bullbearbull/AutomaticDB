"""표와 컬럼의 뜻을 읽고, 알린 설명을 두는 것. PostgreSQL 없이 가짜 연결로 본다."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

from psycopg.types.json import Jsonb

from automaticdb.loading.description import Description
from automaticdb.web import catalog, described


class _Cursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    async def fetchone(self) -> tuple[Any, ...]:
        return (0, 0)


class _Conn:
    """실행한 SQL과 executemany로 받은 값을 적어 둔다."""

    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.rows = rows or []
        self.queries: list[str] = []
        self.kept: list[tuple[Any, ...]] = []

    async def execute(self, query: str, params: Any = None) -> _Cursor:
        self.queries.append(query)
        return _Cursor(self.rows)

    def cursor(self) -> _Conn:
        return self

    async def executemany(self, query: str, params: Any) -> None:
        self.queries.append(query)
        self.kept.extend(params)

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield


def test_a_hidden_parent_table_is_not_named() -> None:
    # 가리키는 표를 숨겼으면 그 이름이 refers_to에 나오면 안 된다.
    # PostgreSQL이 없으므로 SQL에 숨김 조건이 있는지를 본다.
    conn = _Conn(
        [
            (
                "자식",
                "자식 한 건",
                "",
                None,
                True,
                "parent_no",
                "부모 번호",
                "",
                None,
                False,
                "L0",
                "confirmed",
                "bigint",
                "bigint",
                True,
                None,
                False,
                "parents.no",
            )
        ]
    )
    found = asyncio.run(catalog.read_table(cast(Any, conn), "children", "name"))
    assert found.columns[0].name == "parent_no"
    (query,) = conn.queries
    assert "pt.hidden_at IS NULL" in query
    assert "pc.hidden_at IS NULL" in query


def test_a_table_with_no_visible_columns_still_reads() -> None:
    # 목록에 나오는 표인데 컬럼이 모두 숨겨졌거나 지워졌으면,
    # 표가 없다고 하지 말고 컬럼 없이 뜻을 돌려준다.
    conn = _Conn([("빈 표", "한 건", "설명", None, True, *([None] * 13))])
    found = asyncio.run(catalog.read_table(cast(Any, conn), "empty_table", "name"))
    assert (found.label, found.columns) == ("빈 표", ())
    (query,) = conn.queries
    assert "LEFT JOIN catalog.column_entry e" in query


def _told(columns: list[dict[str, Any]], renewed: list[str]) -> Description:
    body = {
        "format_version": "1",
        "service": "collector",
        "datasets": [
            {
                "dataset": "orders",
                "target": "orders",
                "renewed": renewed,
                "columns": columns,
            }
        ],
    }
    return Description.model_validate_json(json.dumps(body))


def test_the_same_meaning_announced_twice_is_the_same() -> None:
    # 컬럼과 renewed의 차례, 빈 단위는 뜻이 아니다. 차례만 바꿔 다시 알리면
    # 바뀐 것으로 보아 사람이 본 답을 버리게 된다.
    first = _told(
        [
            {"name": "amount", "label": "금액", "unit": "원"},
            {"name": "memo", "label": "메모", "unit": ""},
        ],
        ["amount", "memo", "amount"],
    )
    second = _told(
        [
            {"name": "memo", "label": "메모"},
            {"name": "amount", "label": "금액", "unit": "원"},
        ],
        ["memo", "amount"],
    )
    sender = SimpleNamespace(check=lambda target, where: None, token=SimpleNamespace(token_id=7))
    kept: list[Any] = []
    for told in (first, second):
        conn = _Conn()
        asyncio.run(described.keep_description(cast(Any, conn), cast(Any, sender), told))
        (row,) = conn.kept
        assert isinstance(row[3], Jsonb)
        kept.append(row[3].obj)
    assert kept[0] == kept[1]
