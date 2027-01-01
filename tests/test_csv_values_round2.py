"""CSV를 칸으로 나누는 규칙 — 둘째 회에 찾은 것."""

from __future__ import annotations

from automaticdb.loading.csv_file import measure, open_csv, read_rows


def test_spaces_around_a_quoted_cell_are_not_part_of_the_cell() -> None:
    # 구분 기호 뒤에 빈칸을 두고 따옴표로 감싼 칸도 한 칸이다.
    # 따옴표 안의 빈칸과 감싸지 않은 칸의 빈칸은 값 그대로 둔다.
    file = open_csv(
        '이름,메모,값\n가, " 사과,배 " ,1\n나, 메모 ,2\n다,"감,귤" ,3\n'.encode(),
    )
    shape = measure(file)
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    assert [(row.cells, row.misfit) for row in rows] == [
        (["가", " 사과,배 ", "1"], None),
        (["나", " 메모 ", "2"], None),
        (["다", "감,귤", "3"], None),
    ]


def test_a_quoted_header_with_spaces_around_it_is_still_the_header() -> None:
    file = open_csv(' "이름" , "메모" \n "가" , "사과,배" \n'.encode())
    shape = measure(file)
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    assert shape.titles == ("이름", "메모")
    assert [(row.cells, row.misfit) for row in rows] == [(["가", "사과,배"], None)]


def test_spaces_before_a_quoted_cell_do_not_hide_the_delimiter() -> None:
    # 제목에 쉼표가 있어도, 따옴표 안의 쉼표는 구분 기호가 아니다.
    file = open_csv('이름;메모,추가\n가; "사과,배"\n나; "감,귤"\n'.encode())
    shape = measure(file)
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    assert (file.delimiter, shape.titles) == (";", ("이름", "메모,추가"))
    assert [row.cells for row in rows] == [["가", "사과,배"], ["나", "감,귤"]]


def test_a_quote_that_does_not_wrap_the_whole_cell_stays_as_written() -> None:
    # 칸을 끝까지 감싸지 않은 따옴표는 값의 글자다.
    file = open_csv('이름,크기\n가, "12"인치\n나, "b" c\n다, "b" "c"\n'.encode())
    shape = measure(file)
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    assert [row.cells for row in rows] == [
        ["가", ' "12"인치'],
        ["나", ' "b" c'],
        ["다", ' "b" "c"'],
    ]


def test_two_quote_marks_written_apart_do_not_join_rows_or_cells() -> None:
    # 같음표로 쓴 따옴표 둘은 한 칸을 감싸는 따옴표가 아니다.
    file = open_csv('이름,크기,색\n가, ",1\n나, ",2\n다, ", "\n라, ",12"\n'.encode())
    shape = measure(file)
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    assert [row.cells for row in rows] == [
        ["가", ' "', "1"],
        ["나", ' "', "2"],
        ["다", ' "', ' "'],
        ["라", ' "', '12"'],
    ]
