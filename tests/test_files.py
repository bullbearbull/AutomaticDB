"""CSV를 칸으로 나누고 값의 타입을 보는 규칙."""

from __future__ import annotations

import io
import time
import zipfile
from typing import Any

import pytest

from automaticdb.loading.csv_file import (
    UnusableFile,
    measure,
    open_csv,
    read_rows,
    read_text,
)
from automaticdb.loading.inspect import inspect
from automaticdb.loading.naming import propose_name
from automaticdb.loading.values import ColumnType, Guess, fits, tidy


def look(text: str | bytes, **more: Any) -> dict[str, Any]:
    body = text.encode() if isinstance(text, str) else text
    return inspect(open_csv(body), **{"drop_empty_tail": False, "fill_short": False, **more})


@pytest.mark.parametrize(
    ("body", "encoding"),
    [
        ("이름,값\n가,1\n".encode(), "utf-8"),
        ("이름,값\n가,1\n".encode("utf-8-sig"), "utf-8"),
        ("이름,값\n가,1\n".encode("cp949"), "cp949"),
        ("이름,값\n가,1\n".encode("utf-16"), "utf-16"),
    ],
)
def test_korean_files_are_read_whatever_saved_them(body: bytes, encoding: str) -> None:
    assert read_text(body) == ("이름,값\n가,1\n", encoding)
    assert [c["title"] for c in look(body)["columns"]] == ["이름", "값"]


@pytest.mark.parametrize("delimiter", [",", "\t", ";", "|"])
def test_the_delimiter_is_found(delimiter: str) -> None:
    rows = [["이름", "메모", "값"], ["가", "a,b;c", "1"], ["나", "x", "2"]]
    text = "\n".join(delimiter.join(f'"{cell}"' for cell in row) for row in rows)
    found = look(text)
    assert (found["delimiter"], len(found["columns"])) == (delimiter, 3)


def test_quotes_and_line_breaks_inside_a_cell() -> None:
    found = look('이름,메모\r\n가,"첫 줄\r\n둘째 ""줄"""\r\n나,x\r\n')
    assert (found["rows"], found["line_breaks"]) == (2, {"cells": 1, "lines": [2]})
    file = open_csv('이름,메모\n가,"첫\n둘"\n나,x\n'.encode())
    rows = list(read_rows(file, measure(file), drop_empty_tail=False, fill_short=False))
    # 줄 번호는 행이 시작한 줄이다.
    assert [(row.line, row.cells[1]) for row in rows] == [(2, "첫\n둘"), (4, "x")]


def test_a_long_cell_does_not_hold_the_reader() -> None:
    started = time.monotonic()
    found = look(f"이름,메모\n가,{'x' * 200_000}\n나,a@example.com\n")
    assert time.monotonic() - started < 2
    assert found["columns"][1]["contacts"] == 1


@pytest.mark.parametrize(
    "header", ["A1,홍길동,900101-1234567", "A1,홍길동,010-1234-5678", "A1,a@example.com,1"]
)
def test_a_file_without_titles_is_not_taken(header: str) -> None:
    with pytest.raises(UnusableFile) as caught:
        look(f"{header}\nA2,김철수,1\n")
    assert not any(cell in str(vars(caught.value)) for cell in header.split(","))


def test_a_very_long_cell_is_kept() -> None:
    file = open_csv(f"이름,메모\n가,{'글' * 300_000}\n".encode())
    [row] = read_rows(file, measure(file), drop_empty_tail=False, fill_short=False)
    assert len(row.cells[1]) == 300_000


@pytest.mark.parametrize(
    ("line", "options", "why"),
    [
        ("가,1,,", {}, "empty_tail"),
        ("가,1,,", {"drop_empty_tail": True}, None),
        ("가,1,2", {}, "long"),
        ("가,1,2", {"drop_empty_tail": True}, "long"),
        ("가", {}, "short"),
        ("가", {"fill_short": True}, None),
    ],
)
def test_shifted_rows_are_not_guessed(line: str, options: dict[str, bool], why: str | None) -> None:
    found = look(f"이름,값\n가,1\n{line}\n", **options)
    assert found["misaligned"]["by_reason"] == ({why: 1} if why else {})
    assert found["rows"] == 2


def test_empty_columns_at_the_end_are_not_columns() -> None:
    # 엑셀이 표 옆의 빈 칸까지 저장한 것.
    found = look("이름,값,,\n가,1,,\n나,2,,\n,,,\n")
    assert [c["title"] for c in found["columns"]] == ["이름", "값"]
    assert (found["blank_lines"], found["misaligned"]["count"]) == (1, 0)
    assert look("이름,,값\n가,비밀,1\n")["untitled"] == [1]


def test_what_cannot_be_split_is_refused() -> None:
    with pytest.raises(UnusableFile, match="3번째 줄"):
        look('이름,값\n가,1\n"나,2\n다,3\n')
    with pytest.raises(UnusableFile, match="300개"):
        look(",".join(f"c{n}" for n in range(301)) + "\n")
    with pytest.raises(UnusableFile, match="1,000자"):
        look(f"이름,{'가' * 1001}\n가,1\n")


def test_the_delimiter_is_not_taken_from_inside_quotes() -> None:
    found = look('co;de,"no;te"\na;b,"c;d"\ne;f,"g;h"\n')
    assert (found["delimiter"], found["columns"][0]["title"]) == (",", "co;de")


def test_a_sep_line_names_the_delimiter() -> None:
    # 엑셀이 구분 기호를 알리려고 첫 줄에 적는 표시.
    body = "sep=;\r\n이름;값\r\n가;1\r\n"
    assert read_text(body.encode()) == (body, "utf-8")
    found = look(body)
    assert (found["delimiter"], [c["title"] for c in found["columns"]]) == (";", ["이름", "값"])
    file = open_csv(body.encode())
    rows = list(read_rows(file, measure(file), drop_empty_tail=False, fill_short=False))
    # 줄 번호는 원래 파일의 것이다.
    assert [(row.line, row.cells) for row in rows] == [(3, ["가", "1"])]


def test_a_chosen_delimiter_wins_over_the_sep_line() -> None:
    file = open_csv("sep=;\r\n이름,값\r\n가,1\r\n".encode(), ",")
    shape = measure(file)
    assert (file.delimiter, shape.titles) == (",", ("이름", "값"))
    rows = list(read_rows(file, shape, drop_empty_tail=False, fill_short=False))
    assert [(row.line, row.cells) for row in rows] == [(3, ["가", "1"])]


def test_a_column_named_sep_is_not_the_marker() -> None:
    found = look("sep,값\n가,1\n나,2\n")
    assert [c["title"] for c in found["columns"]] == ["sep", "값"]


def test_a_ctrl_z_at_the_end_is_not_a_row() -> None:
    assert read_text("이름,값\n가,1\n\x1a".encode()) == ("이름,값\n가,1\n", "utf-8")
    assert read_text("이름,값\n가,1\x1a".encode()) == ("이름,값\n가,1", "utf-8")
    found = look("이름,값\n가,1\n\x1a")
    assert (found["rows"], found["misaligned"]["count"]) == (1, 0)
    # 끝이 아니라 가운데 있는 것은 값의 일부로 남는다.
    assert "\x1a" in read_text("이름,값\n가,1\x1a\n나,2\n".encode())[0]


@pytest.mark.parametrize(
    ("body", "what"),
    [
        (b"%PDF-1.7\n1 0 obj\n", "PDF 문서"),
        (b"\x89PNG\r\n\x1a\n\x00\x00", "PNG 이미지"),
        (b"\xff\xd8\xff\xe0\x00\x10", "JPG 이미지"),
        (b"PK\x03\x04\x14\x00\x00\x00", "ZIP 압축"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", r"\.xls, 한글 \.hwp"),
    ],
)
def test_a_disguised_file_is_refused_by_what_it_is(body: bytes, what: str) -> None:
    with pytest.raises(UnusableFile, match=what):
        open_csv(body)


def test_an_excel_file_that_ends_in_csv_is_told() -> None:
    # .xlsx는 xl/라는 이름이 든 ZIP이다. 풀어 보지 않고 첫 바이트만 본다.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
    with pytest.raises(UnusableFile, match="xlsx"):
        open_csv(buffer.getvalue())


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        (
            "bigint",
            ["0", "-12", "9223372036854775807"],
            ["1.0", "9223372036854775808", "1,000", "１", "007", "+5", "-01"],
        ),
        (
            "numeric",
            ["1.50", ".5", "0.5", "-3", "12345678901234567890.123"],
            ["NaN", "1e5", "1,000", "", "00.5", "+1.5"],
        ),
        ("date", ["2026-02-28"], ["2026-02-29", "today", "2026-2-1", "2026-12-01 09:00"]),
        ("timestamp", ["2026-12-01 09:00", "2026-12-01T09:00:00.5"], ["2026-12-01", "now"]),
        ("timestamp", [], ["2026-12-01 09:00+09:00", "2026-12-01 25:00", "2026-12-01 09:00.5"]),
        ("timestamptz", ["2026-12-01T09:00:00Z", "2026-12-01 09:00+09"], ["2026-12-01 09:00"]),
        # 시간대를 초까지 적은 것. 오래된 시각에 쓰인다.
        ("timestamptz", ["2026-12-01T09:00:00+07:30:00"], ["2026-12-01T09:00:00+07:30:60"]),
        ("boolean", ["true", "FALSE"], ["1", "Y", "yes"]),
    ],
)
def test_values_fit_only_when_nothing_is_lost(
    kind: ColumnType, good: list[str], bad: list[str]
) -> None:
    assert [text for text in good if not fits(text, kind)] == []
    assert [text for text in bad if fits(text, kind)] == []


@pytest.mark.parametrize(
    ("values", "kind"),
    [
        (["1", "2"], "bigint"),
        (["1", "2.5"], "numeric"),
        # 앞의 0이 뜻을 갖는다.
        (["06234", "12345"], "text"),
        (["+821012345678"], "text"),
        (["2026-12-01", "2026-12-02"], "date"),
        (["2026-12-01 09:00", "2026-12-01 10:00"], "timestamp"),
        (["2026-12-01T09:00:00+07:30:00"], "timestamptz"),
        (["true", "false"], "boolean"),
        (["1", "없음"], "text"),
        ([], "text"),
    ],
)
def test_types_are_guessed_from_every_value(values: list[str], kind: str) -> None:
    guess = Guess()
    for value in values:
        guess.see(value)
    assert guess.answer(seen=len(values)) == kind


def test_codes_and_marked_numbers_stay_text() -> None:
    found = look('고객번호,우편번호,금액\n12,06234,"1,200원"\n13,12345,"3,000원"\n')
    assert [c["type"] for c in found["columns"]] == ["text", "text", "text"]
    assert found["columns"][2]["money"] == 2


def test_money_shapes_that_were_missed_are_counted() -> None:
    found = look(
        '되돌림,외화,합계,원화\n"-₩1,234","￦1,234",1234원,"-1234원"\n"₩2,000",$5,456원,1.5원\n'
    )
    assert [c["money"] for c in found["columns"]] == [2, 2, 2, 2]
    # 부호가 통화 기호 뒤에 오는 것도 금액이다.
    found = look('이름,값\n가,"₩-1,234"\n나,"$ +1,234.50"\n')
    assert found["columns"][1]["money"] == 2
    # 연락처로 볼 수 있는 값은 금액으로 세지 않는다.
    found = look("이름,값\n가,01012345678원\n나,010-1234-5678\n")
    assert (found["columns"][1]["contacts"], found["columns"][1]["money"]) == (2, 0)
    found = look("이름,값\n1234,2026-12-01\n010-1234-5678,3원색\n")
    assert [c["money"] for c in found["columns"]] == [0, 0]


def test_camel_case_code_titles_are_seen() -> None:
    found = look("userId,productCode,orderNo\n123,456,789\n124,457,790\n")
    assert [c["type"] for c in found["columns"]] == ["text", "text", "text"]
    found = look("Paid,period,video,Encode\n1,2,3,4\n5,6,7,8\n")
    assert [c["type"] for c in found["columns"]] == ["bigint", "bigint", "bigint", "bigint"]


def test_a_column_without_repeats_is_told() -> None:
    # 밀린 행은 넣지 않으므로 세지 않는다.
    found = look("사번,이름\n1,가\n2,가\n3\n")
    assert [(c["type"], c["unique"]) for c in found["columns"]] == [("text", True), ("text", False)]


def test_blank_cells_are_empty_values() -> None:
    assert [tidy("", "text"), tidy(" 1 ", "bigint"), tidy("  ", "date")] == [None, "1", None]
    # 글자는 받은 그대로 둔다.
    assert tidy(" 가 ", "text") == " 가 "


def test_names_are_proposed_from_titles() -> None:
    taken = {"name"}
    assert propose_name("Order No.", taken, "x") == "order_no"
    assert propose_name("Name", taken, "x") == "name_2"
    assert propose_name("발주번호", taken, "x") == "baljubeonho"
    assert propose_name("2026", taken, "column_1") == "column_1"
    assert len(propose_name("가나다라" * 40, taken, "x")) <= 63


def test_blank_cells_do_not_change_the_guess() -> None:
    guess = Guess()
    for value in ["1", " ", "", "2"]:
        guess.see(value)
    assert guess.answer(seen=2) == "bigint"


def test_fraction_digits_past_microseconds_must_be_zero() -> None:
    assert fits("2026-12-01T09:00:00.123456000Z", "timestamptz")
    assert fits("2026-12-01 09:00:00.5000000", "timestamp")
    assert not fits("2026-12-01T09:00:00.123456789Z", "timestamptz")
    assert not fits("2026-12-01 09:00:00.1234561", "timestamp")


def test_zoned_edge_years_are_refused() -> None:
    # 서버의 시간대로 옮기면 10000년이나 기원전이 될 수 있다.
    for value in ("9999-12-31T23:59:59Z", "0001-01-01T00:00:00Z", "9999-01-01 00:00+09"):
        assert not fits(value, "timestamptz")
    assert fits("9998-12-31T23:59:59-15:00", "timestamptz")
    assert fits("0002-01-01T00:00:00+15:00", "timestamptz")
    assert fits("9999-12-31 23:59:59", "timestamp")


def test_a_very_long_fraction_of_a_second_is_refused() -> None:
    assert fits("2026-12-01T09:00:00.500000000Z", "timestamptz")
    for value in ("2026-12-01T09:00:00.5" + "0" * 200 + "Z", "2026-12-01 09:00:00.5000000000"):
        assert not fits(value, "timestamptz" if value.endswith("Z") else "timestamp")


def test_blank_lines_at_the_top_do_not_hide_the_delimiter() -> None:
    # 빈 줄은 행으로 세지 않으므로, 구분 기호를 고를 때도 제목 줄을 봐야 한다.
    found = look("   \n이름;값\n가;1\n나;2\n")
    assert (found["delimiter"], [c["title"] for c in found["columns"]]) == (";", ["이름", "값"])
    found = look("\n" * 60 + "이름\t값\n가\t1\n")
    assert (found["delimiter"], [c["title"] for c in found["columns"]]) == ("\t", ["이름", "값"])


def test_a_sep_line_with_spaces_is_still_the_marker() -> None:
    # 표시 줄 앞뒤에 빈칸이 붙거나 대문자로 적혀도 제목 줄로 읽으면 안 된다.
    for marker in ("sep=; ", "  sep=;", "SEP=;"):
        found = look(f"{marker}\n이름;값\n가;1\n")
        assert (found["delimiter"], [c["title"] for c in found["columns"]]) == (
            ";",
            ["이름", "값"],
        )
        assert found["rows"] == 1


def test_a_repeated_bom_does_not_stick_to_the_first_title() -> None:
    # BOM이 겹쳐 붙은 파일도 첫 제목은 그대로여야 한다.
    body = b"\xef\xbb\xbf\xef\xbb\xbf" + "이름,값\n가,1\n".encode()
    assert read_text(body) == ("이름,값\n가,1\n", "utf-8")
    assert [c["title"] for c in look(body)["columns"]] == ["이름", "값"]
    wide = b"\xff\xfe" + "\ufeff이름,값\n가,1\n".encode("utf-16-le")
    assert [c["title"] for c in look(wide)["columns"]] == ["이름", "값"]


def test_many_boms_are_dropped_in_one_pass() -> None:
    # 표시가 아주 많이 겹쳐도 파일을 거듭 베끼지 않는다.
    body = b"\xef\xbb\xbf" * 400_000 + "이름,값\n가,1\n".encode()
    start = time.perf_counter()
    text, _ = read_text(body)

    assert text.startswith("이름")
    assert time.perf_counter() - start < 2


def test_a_bom_before_cp949_text_is_read() -> None:
    # UTF-8 BOM만 붙고 본문은 cp949인 파일도 거절하지 않고 읽어야 한다.
    body = b"\xef\xbb\xbf" + "이름,값\n가,1\n".encode("cp949")
    assert read_text(body) == ("이름,값\n가,1\n", "cp949")
    assert [c["title"] for c in look(body)["columns"]] == ["이름", "값"]
