"""저장소의 파일을 고치지 않고 업무 표를 바꾼다."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import KEEPER, Server, as_account, read_stopped
from tests.device import Device
from tests.loading import Load

ORDERS = "번호,거래처,금액,발주일\nA-1,가나,12000,2026-12-01\nA-2,다라,5,2026-12-02\n"


@pytest.fixture(scope="module")
def pair(new_server: Callable[[], Server]) -> tuple[Server, Device]:
    one = new_server()
    one.start()
    device = one.register()
    # 숨기고 지우는 일에는 기기가 둘 있어야 한다.
    assert one.add_device(device, Device(one.origin))[0] == 200
    return one, device


@pytest.fixture
def made(pair: tuple[Server, Device], request: pytest.FixtureRequest) -> tuple[Server, str]:
    """시험마다 새로 만드는 표."""
    server, _ = pair
    name = "t_" + str(abs(hash(request.node.name)))
    Load(server, ORDERS, name, new={"beonho": {"is_key": True}}).run()
    return server, name


@pytest.fixture
def server_with_keys(pair: tuple[Server, Device]) -> tuple[Server, str]:
    server, _ = pair
    text = "번호,값\n1,가\n1.0,나\n"
    Load(server, text, "near_keys", new={"beonho": {"is_key": True, "type": "text"}}).run()
    return server, "near_keys"


def edit(server: Server, action: str, table: str, **more: Any) -> tuple[int, dict[str, Any]]:
    return server.call("/v1/changes", {"action": action, "table": table, **more})


def column(server: Server, table: str, name: str) -> dict[str, Any]:
    columns = server.ask(f"/v1/tables/{table}")["columns"]
    found: dict[str, Any] = next(c for c in columns if c["name"] == name)
    return found


def test_meanings_are_changed_and_read_back(made: tuple[Server, str]) -> None:
    server, table = made
    words = {"label": "발주", "row_meaning": "발주 한 건", "description": "거래처에 낸 발주"}
    assert edit(server, "table.describe", table, **words)[0] == 200
    meaning = {"label": "발주 금액", "description": "부가세를 뺀 금액", "unit": "원"}
    assert (
        edit(server, "column.describe", table, column="geumaek", sensitivity="L1", **meaning)[0]
        == 200
    )
    seen = server.ask(f"/v1/tables/{table}")
    assert {k: seen[k] for k in words} == words
    assert edit(server, "table.describe", table, **words | {"row_meaning": " "})[0] == 200
    assert server.ask(f"/v1/tables/{table}")["row_meaning"] == ""
    found = column(server, table, "geumaek")
    assert {k: found[k] for k in meaning} == meaning
    assert (found["sensitivity"], found["sensitivity_status"]) == ("L1", "confirmed")
    history = server.ask(f"/v1/changes?table={table}")["changes"]
    assert [one["what"] for one in history] == [
        "table.describe",
        "column.describe",
        "table.describe",
        "table.create",
    ]
    assert history[0]["by"] == "김관리"


def test_a_table_and_a_column_are_renamed(made: tuple[Server, str]) -> None:
    server, table = made
    assert edit(server, "column.rename", table, column="geumaek", to="amount")[0] == 200
    assert edit(server, "table.rename", table, to=f"{table}_x")[0] == 200
    assert server.rows(table=f"{table}_x", select=["amount"]) == [["12000"], ["5"]]
    assert server.call(f"/v1/tables/{table}")[0] == 404
    # 파일의 제목은 그대로여도 어디에 넣을지 안다.
    load = Load(server, ORDERS + "A-3,마바,7,2026-12-03\n", f"{table}_x", mode="upsert")
    assert [c["column"] for c in load.inspect()["columns"]][2] == "amount"
    assert load.run()["added"] == 1
    status, answer = edit(server, "column.rename", f"{table}_x", column="amount", to="beonho")
    assert (status, answer["error"]["code"]) == (409, "conflict")


def test_a_type_changes_only_when_nothing_is_lost(made: tuple[Server, str]) -> None:
    server, table = made
    assert edit(server, "column.type", table, column="geumaek", type="numeric")[0] == 200
    assert edit(server, "column.type", table, column="geumaek", type="text")[0] == 200
    assert column(server, table, "geumaek")["type"] == "text"
    assert edit(server, "column.type", table, column="geumaek", type="bigint")[0] == 200
    status, answer = edit(server, "column.type", table, column="georaecheo", type="bigint")
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert server.rows(table=table)[0] == ["A-1", "가나", "12000", "2026-12-01"]


def test_a_type_waits_for_the_values_undo_would_bring_back(made: tuple[Server, str]) -> None:
    server, table = made
    Load(server, "번호,거래처\nA-1,007\nA-2,1\n", table, mode="upsert").run()
    Load(server, "번호,거래처\nA-1,7\n", table, mode="upsert").run()
    status, answer = edit(server, "column.type", table, column="georaecheo", type="bigint")
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert "되돌릴 때" in answer["error"]["message"]


def test_keys_that_become_the_same_number_are_told(server_with_keys: tuple[Server, str]) -> None:
    server, table = server_with_keys
    status, answer = edit(server, "column.type", table, column="beonho", type="numeric")
    assert status == 409
    assert "달라지거나" in answer["error"]["message"]


def test_hiding_waits_before_dropping(
    pair: tuple[Server, Device], made: tuple[Server, str]
) -> None:
    server, table = made
    _, device = pair
    hide = {"action": "schema.hide", "table": table, "column": "geumaek"}
    # 기기로 확인하지 않는 길로는 숨길 수 없다.
    assert server.call("/v1/changes", hide)[0] == 400
    assert server.change(device, **hide)[0] == 200
    assert "geumaek" not in [c["name"] for c in server.ask(f"/v1/tables/{table}")["columns"]]
    assert server.query(table=table, select=["geumaek"])[0] == 400
    assert len(server.rows(table=table)[0]) == 3
    [hidden] = [h for h in server.ask("/v1/hidden")["hidden"] if h["table"] == table]
    assert hidden["column"] == "geumaek"
    status, answer = server.change(device, **{**hide, "action": "schema.drop"})
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert edit(server, "column.restore", table, column="geumaek")[0] == 200
    assert server.rows(table=table)[0][2] == "12000"
    # 숨긴 지 30일이 지난 것처럼 만들면 지운다.
    assert server.change(device, **hide)[0] == 200
    aged = as_account(
        server,
        KEEPER,
        "schema_writer",
        "UPDATE catalog.column_entry SET hidden_at = hidden_at - interval '31 days'"
        " WHERE hidden_at IS NOT NULL",
    )
    assert aged.returncode == 0, aged.stderr
    assert server.change(device, **{**hide, "action": "schema.drop"})[0] == 200
    assert edit(server, "column.restore", table, column="geumaek")[0] == 400


def test_a_whole_table_is_hidden_and_restored(
    pair: tuple[Server, Device], made: tuple[Server, str]
) -> None:
    server, table = made
    _, device = pair
    assert server.change(device, action="schema.hide", table=table)[0] == 200
    assert server.call(f"/v1/tables/{table}")[0] == 404
    assert server.query(table=table)[0] == 404
    assert (
        Load(server, "번호\nA-9\n", table).server.call(
            f"/v1/loads/inspect?table={table}", b"a\n1\n"
        )[0]
        == 404
    )
    assert edit(server, "table.restore", table)[0] == 200
    assert len(server.rows(table=table)) == 2


def test_the_key_cannot_be_hidden_or_retyped(
    pair: tuple[Server, Device], made: tuple[Server, str]
) -> None:
    server, table = made
    _, device = pair
    status, _ = server.change(device, action="schema.hide", table=table, column="beonho")
    assert status in (400, 409)
    assert edit(server, "column.replacement", table, column="beonho", replacement="other")[0] in (
        400,
        409,
    )


def test_personal_columns_need_to_say_whose(made: tuple[Server, str]) -> None:
    server, table = made
    assert (
        edit(server, "table.subject", table, subject={"answer": "column", "column": "beonho"})[0]
        == 200
    )
    assert column(server, table, "beonho")["is_subject"] is True
    systems = server.ask("/v1/number-systems")["number_systems"]
    assert any("번호" in "".join(one["used_by"]) for one in systems)


def test_a_table_is_marked_when_a_column_turns_personal(pair: tuple[Server, Device]) -> None:
    server, _ = pair
    key = {"beonho": {"is_key": True}}
    personal = {"column": "bigo", "label": "비고", "description": "", "unit": None}
    personal["sensitivity"] = "L2"
    # 묻지 않은 표는 개인정보가 있다고 적는다.
    Load(server, "번호,비고\n1,\n", "not_asked", new=key, subject=None).run()
    assert server.ask("/v1/tables/not_asked")["subject"] is None
    assert edit(server, "column.describe", "not_asked", **personal)[0] == 200
    assert server.ask("/v1/tables/not_asked")["subject"] == "no_column"
    # 사람이 없다고 답한 것은 저절로 바꾸지 않는다.
    Load(server, "번호,비고\n1,\n", "answered", new=key, subject={"answer": "nobody"}).run()
    status, answer = edit(server, "column.describe", "answered", **personal)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert server.ask("/v1/tables/answered")["subject"] == "nobody"


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"action": "column.add", "new": {"name": "select", "label": "x", "type": "text"}}, 200),
        ({"action": "column.add", "new": {"name": "_row", "label": "x", "type": "text"}}, 400),
        ({"action": "column.add", "new": {"name": "x", "label": "x", "type": "json"}}, 400),
        ({"action": "column.add", "new": {"name": "geumaek", "label": "x", "type": "text"}}, 409),
        ({"action": "column.rename", "column": "geumaek", "to": 'x"; drop'}, 400),
        ({"action": "column.rename", "column": "nothing", "to": "x"}, 400),
        ({"action": "table.rename", "to": "x\x00"}, 400),
        ({"action": "table.drop"}, 400),
    ],
)
def test_odd_changes(made: tuple[Server, str], change: dict[str, Any], status: int) -> None:
    server, table = made
    assert server.call("/v1/changes", {"table": table, **change})[0] == status
    assert len(server.rows(table=table)) == 2


def test_what_each_role_can_do(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    device = server.register()
    assert server.add_device(device, Device(server.origin))[0] == 200
    Load(server, ORDERS, "orders", new={"beonho": {"is_key": True}}).run()

    def become(role: str) -> None:
        # 역할을 바꾸는 기능은 아직 없다. 꺼 두고 DB의 관리자로 바꾼다.
        server.stop()
        change = f"UPDATE access.account SET role = '{role}' RETURNING role"
        assert read_stopped(server, change) == [role]
        server.start()

    more = Load(server, "번호,거래처\nA-7,일곱\n", "orders")
    new = Load(server, ORDERS, "by_an_editor", new={"beonho": {"is_key": True}})
    reveal = {"action": "number.reveal", "table": "orders", "column": "beonho", "rows": [["A-1"]]}
    words = {"label": "x", "row_meaning": "x", "description": ""}
    assert server.ask("/v1/feeds")["ai"] == "unavailable"
    become("editor")
    # AI를 켜고 끄는 것은 관리자의 일이다.
    assert server.ask("/v1/feeds")["ai"] is None
    more.run()
    for status, answer in (
        new.open(),
        edit(server, "table.describe", "orders", **words),
        server.change(device, action="schema.hide", table="orders"),
        server.change(device, **reveal),
        server.call("/v1/number-key"),
    ):
        assert (status, answer["error"]["code"]) == (403, "out_of_scope")
    become("viewer")
    assert len(server.rows(table="orders")) == 3
    inspect = server.call("/v1/loads/inspect", b"a\n1\n")
    for status, answer in (more.undo(), more.send(), inspect, server.call("/v1/loads")):
        assert (status, answer["error"]["code"]) == (403, "out_of_scope")
    server.stop()
