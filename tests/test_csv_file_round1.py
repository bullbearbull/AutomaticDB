"""사람이 올린 CSV를 칸으로 나누는 규칙 — 첫 회에 찾은 것."""

from __future__ import annotations

from automaticdb.loading.csv_file import measure, open_csv, read_rows


def test_a_sep_line_with_cr_line_endings_is_still_the_marker() -> None:
    # 옛 맥에서 저장한 CSV처럼 줄 끝이 CR뿐이어도 첫 줄의 sep= 표시는 구분 기호를 알려 준다.
    file = open_csv("sep=;\r이름;값\r가;1\r나;2\r".encode())
    assert (file.delimiter, file.sep_line) == (";", True)
    shape = measure(file)
    assert (shape.titles, shape.rows) == (("이름", "값"), 2)
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    # 줄 번호는 표시 줄까지 센 원래 파일의 것이다.
    assert [(row.line, row.cells) for row in rows] == [(3, ["가", "1"]), (4, ["나", "2"])]
