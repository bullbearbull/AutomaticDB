"""API가 주는 답."""

from __future__ import annotations

import urllib.request
from typing import Any

import pytest

from tests.conftest import Server

ORDERS = "sample_purchase_order"


def test_health_answers_without_a_login(server: Server) -> None:
    status, answer, _ = server.send("/v1/health")
    assert status == 200
    assert answer["ok"] is True
    assert answer["request_id"].startswith("req_")
    assert "no_person" not in [item["code"] for item in answer["notes"]]


def test_tables_and_columns_carry_their_meaning(server: Server) -> None:
    _, answer = server.call("/v1/tables")
    assert [(t["name"], t["approx_rows"]) for t in answer["data"]["tables"]] == [
        (ORDERS, 40),
        ("sample_supplier", 3),
    ]
    _, answer = server.call(f"/v1/tables/{ORDERS}")
    amount = next(c for c in answer["data"]["columns"] if c["name"] == "amount_krw")
    assert (amount["label"], amount["unit"], amount["type"]) == ("금액", "KRW", "numeric")
    assert amount["nullable"] is True
    assert {c["setting"] for c in answer["data"]["columns"]} == {"block"}


def test_query_returns_rows_in_the_order_asked(server: Server) -> None:
    status, answer = server.query(
        table=ORDERS,
        select=["order_no", "ordered_on", "amount_krw", "is_canceled"],
        order_by=[{"column": "ordered_on", "dir": "desc"}],
        limit=2,
    )
    assert status == 200
    # 30일은 29번뿐이고, 29일은 28번뿐이다.
    assert answer["data"]["rows"] == [
        ["PO-0029", "2026-11-30", "362500", False],
        ["PO-0028", "2026-11-29", "350000", False],
    ]
    assert [c["name"] for c in answer["data"]["columns"]][2] == "amount_krw"
    assert [item["code"] for item in answer["notes"]] == ["truncated"]


def test_numbers_are_sorted_as_numbers(server: Server) -> None:
    def amounts(direction: str) -> list[str | None]:
        order = [{"column": "amount_krw", "dir": direction}]
        rows = server.rows(table=ORDERS, select=["amount_krw"], order_by=order)
        return [row[0] for row in rows]

    known = [str(n * 12500) for n in range(1, 41) if n % 13]
    empty = [None] * 3
    assert amounts("asc") == known + empty
    assert amounts("desc") == known[::-1] + empty


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ({"column": "order_no", "op": "eq", "value": "PO-0007"}, 1),
        ({"column": "supplier_id", "op": "eq", "value": 2}, 14),
        ({"column": "supplier_id", "op": "in", "value": [1, "2"]}, 27),
        ({"column": "ordered_on", "op": "between", "value": ["2026-11-02", "2026-11-03"]}, 4),
        ({"column": "ordered_on", "op": "lt", "value": "2026-11-02"}, 1),
        ({"column": "amount_krw", "op": "gt", "value": 475000}, 1),
        ({"column": "amount_krw", "op": "is_null"}, 3),
        ({"column": "amount_krw", "op": "is_null", "value": False}, 37),
        # 빈 값 셋도 "다르다"에 든다.
        ({"column": "amount_krw", "op": "ne", "value": "12500"}, 39),
        ({"column": "is_canceled", "op": "eq", "value": True}, 4),
        ({"column": "order_no", "op": "starts_with", "value": "PO-001"}, 10),
        # 글자 그대로 찾는다. 무엇이든 맞는 기호로 읽지 않는다.
        ({"column": "order_no", "op": "starts_with", "value": "PO-%"}, 0),
        ({"column": "order_no", "op": "eq", "value": "' OR '1'='1"}, 0),
    ],
)
def test_conditions(server: Server, condition: dict[str, Any], expected: int) -> None:
    assert len(server.rows(table=ORDERS, where=[condition])) == expected


def test_conditions_are_joined_with_and(server: Server) -> None:
    rows = server.rows(
        table=ORDERS,
        select=["order_no"],
        where=[
            {"column": "supplier_id", "op": "eq", "value": 1},
            {"column": "is_canceled", "op": "eq", "value": True},
        ],
    )
    assert rows == [["PO-0009"], ["PO-0018"], ["PO-0027"], ["PO-0036"]]


@pytest.mark.parametrize(
    ("body", "status", "code", "where"),
    [
        ({"table": "nope"}, 404, "table_not_available", "table"),
        ({"table": "x\x00"}, 404, "table_not_available", "table"),
        ({"table": "x\ud800"}, 400, "invalid_request", "table"),
        ({"table": "pg_authid"}, 404, "table_not_available", "table"),
        ({"table": "business.sample_supplier"}, 404, "table_not_available", "table"),
        ({"table": ORDERS, "select": ["order_no", "x"]}, 400, "column_not_available", "select[1]"),
        ({"table": ORDERS, "select": ['order_no" --']}, 400, "column_not_available", "select[0]"),
        ({"table": ORDERS, "select": ["xmin"]}, 400, "column_not_available", "select[0]"),
        ({"table": ORDERS, "select": []}, 400, "invalid_request", "select"),
        ({"table": ORDERS, "select": ["order_no", "order_no"]}, 400, "invalid_request", "select"),
        (
            {"table": ORDERS, "where": [{"column": "x", "op": "is_null"}]},
            400,
            "column_not_available",
            "where[0]",
        ),
        (
            {"table": ORDERS, "where": [{"column": "order_no", "op": "like", "value": "%"}]},
            400,
            "invalid_request",
            "where[0].op",
        ),
        (
            {"table": ORDERS, "where": [{"column": "amount_krw", "op": "starts_with"}]},
            400,
            "invalid_request",
            "where[0]",
        ),
        (
            {"table": ORDERS, "where": [{"column": "ordered_on", "op": "between", "value": ["1"]}]},
            400,
            "invalid_request",
            "where[0]",
        ),
        ({"table": ORDERS, "order_by": [{"column": "x"}]}, 400, "column_not_available", None),
        ({"table": ORDERS, "limit": 1001}, 400, "invalid_request", "limit"),
        ({"table": ORDERS, "limit": 0}, 400, "invalid_request", "limit"),
        ({"table": ORDERS, "sql": "SELECT 1"}, 400, "invalid_request", "sql"),
        ({}, 400, "invalid_request", "table"),
    ],
)
def test_bad_requests_say_where(
    server: Server, body: dict[str, Any], status: int, code: str, where: str | None
) -> None:
    got, answer = server.query(**body)
    assert (got, answer["ok"], answer["error"]["code"]) == (status, False, code)
    assert answer["error"]["where"] == (where or "order_by[0]")
    assert answer["error"]["what_to_do"]


SECRET = "비밀값8301"


@pytest.mark.parametrize(
    "value",
    [SECRET, [SECRET], f"{SECRET}\x00", f"{SECRET}\ud800", float("nan")],
)
def test_a_value_never_comes_back_in_an_error(server: Server, value: Any) -> None:
    status, answer = server.query(
        table=ORDERS, where=[{"column": "amount_krw", "op": "eq", "value": value}]
    )
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    assert "8301" not in str(answer)
    files = [server.output, *(server.home / "postgres" / "log").iterdir()]
    assert len(files) > 1
    assert all("8301" not in f.read_text() for f in files)


def test_broken_json_and_unknown_addresses_use_the_same_shape(server: Server) -> None:
    status, answer = server.call("/v1/query", b"{")
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    huge = b'{"table": "x", "limit": ' + b"9" * 5000 + b"}"
    status, answer = server.call("/v1/query", huge)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    status, answer = server.call("/docs")
    assert (status, answer["error"]["code"]) == (404, "not_found")
    status, answer = server.call("/v1/query")
    assert (status, answer["error"]["code"]) == (405, "not_found")


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": "localhost:1"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ],
)
def test_other_websites_cannot_call(server: Server, headers: dict[str, str]) -> None:
    status, answer = server.call("/v1/tables", headers=headers)
    assert (status, answer["ok"]) == (403, False)
    assert "data" not in answer


def test_the_screen_is_closed_to_other_sites(server: Server) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    font = "/screen/fonts/IBMPlexSansKR-Regular.woff2"
    for path in ("/", "/screen/app.js", "/screen/style.css", font):
        with opener.open(f"{server.origin}{path}", timeout=20) as answer:
            headers = answer.headers
        rules = dict(
            rule.strip().split(" ", 1) for rule in headers["Content-Security-Policy"].split(";")
        )
        assert rules == {
            "default-src": "'none'",
            "script-src": "'self'",
            "style-src": "'self'",
            "font-src": "'self'",
            "connect-src": "'self'",
            "img-src": "data:",
            "base-uri": "'none'",
            "form-action": "'none'",
            "frame-ancestors": "'none'",
        }
        assert headers["Cross-Origin-Opener-Policy"] == "same-origin"
        assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["X-Content-Type-Options"] == "nosniff"


def test_the_same_address_can_call(server: Server) -> None:
    headers = {
        "Host": f"localhost:{server.port}",
        "Origin": f"http://localhost:{server.port}",
    }
    assert server.call("/v1/tables", headers=headers)[0] == 200


@pytest.mark.parametrize(
    ("asked", "words"),
    [
        (None, "표를 찾을 수 없습니다"),
        ("fr", "표를 찾을 수 없습니다"),
        ("ko-KR,en;q=0.8", "표를 찾을 수 없습니다"),
        ("en", "Table not found"),
        ("fr-FR,en-US;q=0.8,ko;q=0.5", "Table not found"),
    ],
)
def test_answers_are_written_in_the_language_asked(
    server: Server, asked: str | None, words: str
) -> None:
    headers = {"Accept-Language": asked} if asked else {}
    status, answer = server.call("/v1/tables/nowhere", headers=headers)
    assert status == 404
    assert words in answer["error"]["message"]
    # 프로그램이 보는 것은 언어에 따라 달라지지 않는다.
    assert answer["error"]["code"] == "table_not_available"
