"""파일과 조각이 함께 쓰는 대기 표. 검사한 뒤에 바뀐 것과 남은 열쇠를 본다."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.conftest import Server
from tests.loading import Load


@pytest.fixture(scope="module")
def board(new_server: Callable[[], Server]) -> Server:
    """이 파일의 시험만 쓰는 새 서버."""
    server = new_server()
    server.start()
    server.register()
    return server


def test_rows_rejected_before_a_relation_is_removed_are_checked_again(board: Server) -> None:
    Load(
        board,
        "거래처번호,이름\n10,가\n20,나\n",
        "relation_parents",
        new={"georaecheobeonho": {"is_key": True}},
    ).run()
    Load(
        board,
        "번호,거래처\n1,10\n2,20\n",
        "relation_children",
        new={"beonho": {"is_key": True}, "georaecheo": {"type": "text"}},
    ).run()
    board.ask(
        "/v1/changes",
        {
            "action": "column.relation",
            "table": "relation_children",
            "column": "georaecheo",
            "to_table": "relation_parents",
        },
    )
    # 99 는 가리키는 곳이 없어 틀린 행으로 검사된다.
    load = Load(board, "번호,거래처\n3,10\n4,99\n", "relation_children")
    assert load.open()[0] == 200
    assert load.send()[1]["data"]["report"]["rejected"] == {"fk_orphan": 1}
    # 검사한 뒤에 관계를 끊으면 99 도 받아야 할 값이 된다.
    board.ask(
        "/v1/changes",
        {
            "action": "column.relation",
            "table": "relation_children",
            "column": "georaecheo",
            "to_table": None,
        },
    )
    # 예전 검사 결과로 저장하지 않고 다시 검사하게 한다.
    assert load.finish("too_many_wrong")[0] == 409
    assert load.send()[0] == 200
    assert load.finish()[0] == 200
    assert board.rows(table="relation_children") == [
        ["1", "10"],
        ["2", "20"],
        ["3", "10"],
        ["4", "99"],
    ]
