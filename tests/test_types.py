"""여러 타입의 값이 바뀌지 않고 오가는가."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from automaticdb.postgres import WRITER_ROLE
from tests.conftest import KEEPER, Server, as_account

_SETUP = """
CREATE TABLE business.kinds (
    code varchar(3), price numeric(4, 2), big numeric, seen_at timestamptz,
    seen_on timestamp, note jsonb, raw json, flag boolean, hidden text, gone text
);
INSERT INTO business.kinds VALUES
    ('abc', 1.23, 12345678901234567890.0123456789, '2026-12-24 09:00+09',
     '2026-12-24 09:00:00.5', '{"a": 1}', '{}', NULL, 'secret', 'x');
INSERT INTO catalog.table_entry (name, label, row_meaning) VALUES ('kinds', '타입', '한 줄');
INSERT INTO catalog.column_entry (table_id, position, name, label)
SELECT t.table_id, c.n, c.name, c.name FROM catalog.table_entry t, unnest(ARRAY[
    'code', 'price', 'big', 'seen_at', 'seen_on', 'note', 'raw', 'flag', 'gone'
]) WITH ORDINALITY AS c (name, n) WHERE t.name = 'kinds';
ALTER TABLE business.kinds DROP COLUMN gone;
"""


@pytest.fixture(scope="module")
def kinds(new_server: Callable[[], Server]) -> Server:
    server = new_server()
    server.start()
    server.register()
    added = as_account(server, KEEPER, WRITER_ROLE, _SETUP)
    assert added.returncode == 0, added.stderr
    return server


def test_values_keep_every_digit(kinds: Server) -> None:
    status, answer = kinds.query(table="kinds")
    assert status == 200
    names = [column["name"] for column in answer["data"]["columns"]]
    row = dict(zip(names, answer["data"]["rows"][0], strict=True))
    # 뜻을 적지 않은 컬럼(hidden)과 없어진 컬럼(gone)은 나오지 않는다.
    assert list(row) == ["code", "price", "big", "seen_at", "seen_on", "note", "raw", "flag"]
    assert row["big"] == "12345678901234567890.0123456789"
    assert row["seen_on"] == "2026-12-24T09:00:00.5"
    assert re.fullmatch(r"2026-12-2\dT\d\d:00:00[+-]\d\d:\d\d", row["seen_at"])
    assert (row["note"], row["flag"]) == ('{"a": 1}', None)
    assert "secret" not in str(answer)


def test_a_column_without_a_meaning_cannot_be_used(kinds: Server) -> None:
    condition = {"column": "hidden", "op": "eq", "value": "secret"}
    for body in (
        {"select": ["hidden"]},
        {"where": [condition]},
        {"order_by": [{"column": "hidden"}]},
    ):
        status, answer = kinds.query(table="kinds", **body)
        assert (status, answer["error"]["code"]) == (400, "column_not_available")


@pytest.mark.parametrize(
    ("column", "value", "expected"),
    [
        ("code", "abc", 1),
        # 컬럼의 길이와 자릿수에 맞춰 자르거나 반올림하지 않는다.
        ("code", "abcdef", 0),
        ("price", "1.23", 1),
        ("price", "1.234", 0),
        ("price", 1.23, 1),
        ("big", "12345678901234567890.0123456789", 1),
        ("big", Decimal("12345678901234567890.0123456789"), 1),
        ("big", Decimal("12345678901234567890.0123456788"), 0),
        ("seen_at", "2026-12-24T00:00:00Z", 1),
        ("seen_at", "2026-12-24 09:00+09:00", 1),
        ("note", '{"a": 1}', 1),
    ],
)
def test_equal_means_exactly_equal(kinds: Server, column: str, value: Any, expected: int) -> None:
    body = {"table": "kinds", "where": [{"column": column, "op": "eq", "value": value}]}
    # 소수는 글자가 아니라 JSON의 숫자로, 자릿수를 깎지 않고 적어 보낸다.
    text = json.dumps(body, default=lambda number: f"<{number}>")
    status, answer = kinds.call("/v1/query", re.sub(r'"<(.*?)>"', r"\1", text).encode())
    assert (status, len(answer["data"]["rows"])) == (200, expected)


@pytest.mark.parametrize(
    "body",
    [
        {"where": [{"column": "raw", "op": "eq", "value": "{}"}]},
        {"order_by": [{"column": "raw"}]},
        {"where": [{"column": "code", "op": "is_null", "value": "yes"}]},
        {"where": [{"column": "code", "op": "is_null", "value": 0}]},
        {"where": [{"column": "seen_on", "op": "eq", "value": "03/04/2026"}]},
        # 시간대가 없는 시각을 짐작하지 않는다.
        {"where": [{"column": "seen_at", "op": "eq", "value": "2026-12-24T09:00:00"}]},
        {"where": [{"column": "seen_at", "op": "gt", "value": "2026-12-24"}]},
    ],
)
def test_what_a_type_cannot_do_is_a_bad_request(kinds: Server, body: dict[str, Any]) -> None:
    status, answer = kinds.query(table="kinds", **body)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
