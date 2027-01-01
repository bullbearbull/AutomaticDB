"""묶음마다 바꿀 때 새로 낸 번호처럼 보이는 컬럼을 찾는 규칙 — 첫 회에 찾은 것."""

from __future__ import annotations

from typing import Any

import pytest

from tests.feeding import Office, Piece, Program, moment

COLUMNS = ("firm", "receipt", "line", "name", "amount")
KEYS = ("firm",)


@pytest.fixture(scope="module")
def office(new_server: Any) -> Office:
    return Office(new_server())


def deals(name: str, rows: list[tuple[Any, ...]], at: int) -> Piece:
    return Piece(name, COLUMNS, rows, KEYS, "replace", collected_at=moment(at))


def listed(firm: str, receipt: str, first: int, last: int, label: str) -> list[tuple[Any, ...]]:
    """한 묶음의 행들. `line`은 빈 곳 없이 이어지고, `amount`는 되풀이된다."""
    return [(firm, receipt, str(i), f"{label}{i}", str(i % 7)) for i in range(first, last)]


def started(office: Office, name: str, rows: list[tuple[Any, ...]]) -> Program:
    """처음 보내고, 온 대로 확정하고, 다시 보낸다."""
    program = office.program(name)
    office.start(program, deals(name, rows, 0))
    return program


def report_on(office: Office, answer: dict[str, Any]) -> dict[str, Any]:
    (found,) = [w for w in office.feeds()["waiting"] if w["batch_id"] == answer["batch_id"]]
    report: dict[str, Any] = found["report"]
    return report


def test_a_group_that_grew_is_still_checked_for_a_renewed_column(office: Office) -> None:
    # 둘째 묶음은 50행에서 170행으로 늘었는데 접수번호가 r1 그대로다. 모든 묶음에서 바뀐 것이
    # 아니므로 접수번호를 권하면 안 된다. 앞의 행이 100개 이하라는 까닭으로 이 묶음을 빼면,
    # 첫 묶음만 보고 접수번호를 권하고 없어진 행이 없다고 답하게 된다.
    name = "grew_check"
    old = listed("1", "r1", 1, 151, "계정") + listed("2", "r1", 1, 51, "계정")
    program = started(office, name, old)
    new = (
        listed("1", "r2", 1, 151, "계정")
        + listed("2", "r1", 1, 51, "계정")
        + listed("2", "r1", 51, 171, "새")
    )
    answer = program.one(deals(name, new, 100))
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
    report = report_on(office, answer)
    assert (report["deleted"], report["vanished"], report["renewed"]) == (150, 150, [])


def test_a_group_that_grew_can_still_be_told_its_renewed_column(office: Office) -> None:
    # 세 묶음 모두 50행에서 150행으로 늘고 접수번호만 r1에서 r2로 바뀌었다. 앞의 행이 100개
    # 이하라도 새 행이 100개를 넘게 왔으므로, 정말 없어지는 행은 0개이고 접수번호를 권해야 한다.
    name = "grew_offer"
    old = (
        listed("1", "r1", 1, 51, "계정")
        + listed("2", "r1", 1, 51, "계정")
        + listed("3", "r1", 1, 51, "계정")
    )
    program = started(office, name, old)
    new = (
        listed("1", "r2", 1, 151, "계정")
        + listed("2", "r2", 1, 151, "계정")
        + listed("3", "r2", 1, 151, "계정")
    )
    answer = program.one(deals(name, new, 100))
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
    report = report_on(office, answer)
    assert (report["deleted"], report["vanished"], report["renewed"]) == (150, 0, ["receipt"])
