"""프로그램이 보낸 자료를 사람이 보고 확정한다 — 첫 회에 찾은 것."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.conftest import Server
from tests.feeding import Office, Piece

KEYS = ("no", "corp")
COLUMNS = ("no", "corp", "title")


@pytest.fixture(scope="module")
def office(new_server: Callable[[], Server]) -> Office:
    return Office(new_server())


def test_a_piece_with_no_rows_still_marks_the_feed_loaded(office: Office) -> None:
    name = "empty_piece"
    program = office.program(name)
    # 처음 온 자료의 모양을 확정한다. 처음 보낸 조각은 아직 넣지 않았다.
    piece = Piece(name, COLUMNS, [("1", "A", "x")], KEYS)
    assert program.one(piece)["reasons"] == ["new_table"]
    office.confirm(name)
    # 확정한 뒤 들어온 전송은 행이 없어도 넣은 것이다.
    answer = program.one(Piece(name, (), []))
    assert (answer["state"], answer["report"]["row_count"]) == ("loaded", 0)
    feed = office.feed(name)
    assert feed["loaded_at"] is not None
    assert feed["loaded_at"] >= feed["confirmed_at"]
