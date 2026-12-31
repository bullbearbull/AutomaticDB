"""넣기 전에 보는 값과 빈 칸. 빈칸만 있는 칸은 빈 값으로 본다."""

from __future__ import annotations

from automaticdb.loading.csv_file import open_csv
from automaticdb.loading.inspect import inspect
from automaticdb.loading.values import tidy


def test_a_text_cell_of_only_spaces_is_an_empty_value() -> None:
    # 글자는 받은 그대로 두지만, 빈칸만 있는 칸은 값이 아니라 빈 칸이다.
    assert tidy("   ", "text") is None
    assert tidy("\t ", "text") is None
    assert tidy(" 가 ", "text") == " 가 "


def test_the_preview_and_the_saved_value_agree_on_a_blank_text_cell() -> None:
    # 미리보기는 빈칸만 있는 칸을 값으로 세지 않는다. 저장할 때도 같은 규칙이어야 한다.
    found = inspect(
        open_csv("메모,값\n   ,1\n가,2\n".encode()),
        drop_empty_tail=False,
        fill_short=False,
    )
    column = found["columns"][0]
    assert (column["type"], column["filled"]) == ("text", 1)
    assert tidy("   ", column["type"]) is None
