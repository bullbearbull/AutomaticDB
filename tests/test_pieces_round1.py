"""프로그램이 보낸 조각 하나를 검사하고 넣을 때의 틀린 결과."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.conftest import Server
from tests.feeding import Office, Piece

#: 지어낸 주민등록번호.
NUMBER = "900101-1234567"


@pytest.fixture(scope="module")
def office(new_server: Callable[[], Server]) -> Office:
    return Office(new_server())


def test_a_new_key_column_is_not_listed_twice(office: Office) -> None:
    name = "pieces_round1_newkey"
    program = office.program(name)
    first = Piece(
        name, ("area", "month", "price"), [("종로", "01", "5")], ("area", "month"), "replace"
    )
    office.start(program, first)
    # 묶음의 열쇠를 새 컬럼으로 바꾼다. 새 컬럼을 새 컬럼으로, 바뀐 열쇠로 한 번 더 세면 안 된다.
    second = Piece(
        name,
        ("area", "gu", "price"),
        [("종로", "A", "6")],
        ("area", "gu"),
        "replace",
        slice="next",
    )
    answer = program.one(second)
    assert answer["reasons"] == ["new_columns", "keys_changed"]
    assert answer["columns"] == ["gu", "month"]


def test_a_number_column_answered_meanwhile_is_not_asked_again(office: Office) -> None:
    name = "pieces_round1_partial"
    program = office.program(name)
    first = Piece(name, ("no", "corp", "title", "memo"), [("1", "A", "x", "y")], ("no", "corp"))
    office.start(program, first)
    office.server.ask(
        "/v1/changes",
        {"action": "table.subject", "table": name, "subject": {"answer": "no_column"}},
    )
    piece = Piece(
        name,
        ("no", "corp", "title", "memo"),
        [("2", "A", NUMBER, NUMBER)],
        ("no", "corp"),
        slice="nums",
    )
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"], answer["columns"]) == (
        "waiting",
        ["numbers_found"],
        ["title", "memo"],
    )
    office.server.ask(
        "/v1/changes",
        {"action": "column.replacement", "table": name, "column": "title", "replacement": "keep"},
    )
    (waiting,) = [w for w in office.feeds()["waiting"] if w["batch_id"] == answer["batch_id"]]
    assert waiting["numbers"] == ["memo"]
    # 같은 조각을 다시 보내면, 이미 답한 컬럼은 빼고 남은 것만 묻는다.
    again = program.one(piece)
    assert (again["state"], again["reasons"], again["columns"]) == (
        "waiting",
        ["numbers_found"],
        ["memo"],
    )


def test_a_column_not_saved_is_not_looked_at_for_numbers(office: Office) -> None:
    name = "pieces_round1_ignored"
    program = office.program(name)
    office.start(program, Piece(name, ("a", "junk"), [("1", "x")], mode="append"))
    # 넣지 않기로 한 컬럼은 번호의 모양도 묻지 않는다.
    office.confirm(
        name,
        {
            "table": name,
            "mode": "append",
            "columns": [{"name": "a", "column": "a"}, {"name": "junk", "column": None}],
        },
    )
    piece = Piece(name, ("junk", "extra"), [(NUMBER, "z")], mode="append", slice="x")
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"], answer["columns"]) == (
        "waiting",
        ["new_columns"],
        ["extra"],
    )
    assert "junk" not in office.feed(name)["proposal"]["numbers"]
