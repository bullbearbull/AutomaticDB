"""넣기 전에 보는 값. 열에 값이 하나도 없을 때의 답을 고정한다."""

from __future__ import annotations

from typing import Any

from automaticdb.loading.csv_file import open_csv
from automaticdb.loading.inspect import inspect


def look(text: str, **more: Any) -> dict[str, Any]:
    options: dict[str, Any] = {"drop_empty_tail": False, "fill_short": False, **more}
    return inspect(open_csv(text.encode()), **options)


def test_a_column_with_no_value_at_all_is_not_unique() -> None:
    # 모든 행의 칸 수가 제목과 다르면 넣을 행이 하나도 없다.
    found = look("사번,이름\n1,가,더\n2,나,더\n")
    assert [c["filled"] for c in found["columns"]] == [0, 0]
    assert [c["unique"] for c in found["columns"]] == [False, False]


def test_a_file_whose_rows_are_all_short_has_no_key_column() -> None:
    # 값 열을 비워 두고 올린 파일. 고유하다고 답하면 화면이 키로 자동으로 고른다.
    found = look("사번,값\n1\n2\n3\n")
    assert found["misaligned"]["count"] == 3
    assert [c["unique"] for c in found["columns"]] == [False, False]


def test_a_column_filled_in_every_kept_row_is_still_unique() -> None:
    # 넣지 않는 행은 세지 않는다. 값이 서로 다르면 여전히 고유하다.
    found = look("사번,이름\n1,가\n1,나\n3\n")
    assert [(c["unique"], c["filled"]) for c in found["columns"]] == [(False, 2), (True, 2)]
