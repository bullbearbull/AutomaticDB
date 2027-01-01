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
