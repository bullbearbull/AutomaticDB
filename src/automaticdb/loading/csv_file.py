"""사람이 올린 CSV를 칸으로 나눈다.

칸 수가 제목과 다른 줄은 값이 옆 열로 밀렸을 수 있다. 짐작해서 맞추지 않고 틀린 행으로 센다.
따옴표가 규칙에 맞지 않으면 거기서부터 어디까지가 한 행인지 알 수 없어 파일을 받지 않는다.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal, NamedTuple, cast

from automaticdb.loading import numbers
from automaticdb.say import Say

Delimiter = Literal[",", "\t", ";", "|"]
DELIMITERS: tuple[Delimiter, ...] = (",", "\t", ";", "|")

#: 엑셀이 구분 기호를 알리려고 첫 줄에 적는 표시.
_SEP_LINE = re.compile(r"[ \t]*sep=([,;\t|])[ \t]*", re.IGNORECASE)
#: 사람이 실제로 올리는 바이너리 파일의 첫 바이트 표식. 내용을 풀어 보지 않고 여기서만 본다.
_BINARIES: tuple[tuple[bytes, Say, Say], ...] = (
    (
        b"%PDF-",
        Say("PDF 문서는 CSV로 읽을 수 없습니다.", "PDF documents can't be read as CSV."),
        Say(
            "문서 대신 표가 들어 있는 CSV 파일을 올리세요.",
            "Upload a CSV file with the table instead.",
        ),
    ),
    (
        b"\x89PNG\r\n\x1a\n",
        Say("PNG 이미지는 CSV로 읽을 수 없습니다.", "PNG images can't be read as CSV."),
        Say(
            "이미지 대신 표가 들어 있는 CSV 파일을 올리세요.",
            "Upload a CSV file with the table instead.",
        ),
    ),
    (
        b"\xff\xd8\xff",
        Say("JPG 이미지는 CSV로 읽을 수 없습니다.", "JPG images can't be read as CSV."),
        Say(
            "이미지 대신 표가 들어 있는 CSV 파일을 올리세요.",
            "Upload a CSV file with the table instead.",
        ),
    ),
    (
        # 예전 엑셀, 한글, 워드 파일과 암호를 건 엑셀 파일의 첫 바이트가 모두 같다.
        b"\xd0\xcf\x11\xe0",
        Say(
            "엑셀 .xls, 한글 .hwp, 워드 .doc 같은 문서나 암호가 걸린 엑셀 파일은 CSV로 읽을 수 "
            "없습니다.",
            "Documents such as .xls, .hwp, and .doc, and password-protected Excel files, can't "
            "be read as CSV.",
        ),
        Say(
            "엑셀에서 표를 'CSV UTF-8(쉼표로 분리)' 형식으로 저장한 뒤 올리세요.",
            "In Excel, save the table as 'CSV UTF-8 (Comma delimited)', then upload it.",
        ),
    ),
)

#: 구분 기호를 고를 때 보는 줄.
_LOOK_LINES = 50
#: 제목이 없는 끝의 열이 이만큼 비어 있으면 열로 보지 않는다.
_EMPTY_SHARE = 0.95
#: PostgreSQL의 한 행은 8KB를 넘지 못한다. 긴 값은 따로 두지만, 짧은 값은 칸마다 24바이트까지
#: 행에 남는다. 이만큼이면 무엇이 들어도 넘지 않는다.
MOST_COLUMNS = 300
LONGEST_TITLE = 1000
#: 이보다 긴 칸은 파이썬의 csv가 받지 않는다. 처음 값은 약 13만 자라 긴 글이 걸린다.
csv.field_size_limit(100_000_000)


class UnusableFile(Exception):
    """받을 수 없는 파일. 까닭과 할 일을 사람에게 보여 준다."""

    def __init__(self, message: Say, what_to_do: Say) -> None:
        super().__init__(message)
        self.message = message
        self.what_to_do = what_to_do


def no_titles() -> UnusableFile:
    return UnusableFile(
        Say(
            "첫 줄에 제목 대신 번호나 연락처가 있습니다.",
            "The first line has numbers or contact details instead of column titles.",
        ),
        Say(
            "첫 줄에 컬럼 제목을 넣고, 그 아래에 행을 넣어 다시 올리세요.",
            "Put column titles on the first line and the rows below, then upload it again.",
        ),
    )


class Record(NamedTuple):
    #: 이 행이 시작한 줄.
    line: int
    cells: list[str]


#: 칸 수가 맞지 않는 까닭. 넘친 칸이 비었는지, 글자가 있는지, 모자라는지.
Misfit = Literal["empty_tail", "long", "short"]


class Row(NamedTuple):
    line: int
    #: 제목의 차례대로. 맞지 않는 줄이면 받은 그대로다.
    cells: list[str]
    misfit: Misfit | None


@dataclass
class CsvFile:
    text: str
    encoding: str
    delimiter: Delimiter
    #: 첫 줄이 엑셀의 구분 기호 표시다. 행으로 세지 않는다.
    sep_line: bool = False
    #: 모두 빈 줄. 읽으면서 센다.
    blank_lines: int = field(default=0, init=False)

    def records(self) -> Iterator[Record]:
        reader = csv.reader(
            io.StringIO(_spaces_around_quotes(self.text, self.delimiter), newline=""),
            delimiter=self.delimiter,
            strict=True,
        )
        self.blank_lines = 0
        line = 1
        skipped = self.sep_line
        try:
            for cells in reader:
                if skipped:
                    # 표시 줄은 건너뛰되 줄 번호는 원래 파일의 것을 유지한다.
                    skipped = False
                    line = reader.line_num + 1
                    continue
                if any(cell.strip() for cell in cells):
                    yield Record(line, cells)
                else:
                    self.blank_lines += 1
                line = reader.line_num + 1
        except csv.Error as error:
            raise UnusableFile(
                Say(
                    f"{line}번째 줄에서 시작하는 행의 따옴표가 맞지 않아, 그 뒤로는 행을 구분할 "
                    "수 없습니다.",
                    f"The quotes don't match in the row that starts on line {line}, so the rows "
                    "after it can't be told apart.",
                ),
                Say(
                    "그 줄의 따옴표를 고쳐서 다시 올리세요. 값에 들어 있는 따옴표는 두 번 "
                    "적습니다.",
                    "Fix the quotes on that line and upload it again. A quote inside a value is "
                    "written twice.",
                ),
            ) from error


@dataclass(frozen=True)
class Shape:
    """제목과 열의 수."""

    titles: tuple[str, ...]
    #: 제목 줄에 있던 칸의 수. 제목이 없는 끝의 열까지 센다.
    header_cells: int
    #: 제목이 없는데 글자가 든 열. 이름을 적거나 버려야 한다.
    untitled: tuple[int, ...]
    rows: int


def read_text(body: bytes) -> tuple[str, str]:
    """글자로 바꾼다. 어느 인코딩인지도 돌려준다. 표가 아니라 그림·문서인 바이너리는 거절한다."""
    _refuse_binary(body)
    # BOM이 겹쳐 붙었거나 cp949 본문 앞에 붙었으면 표시만 떼고 본문을 읽는다.
    start = 0
    while body.startswith(b"\xef\xbb\xbf", start):
        start += 3
    body = body[start:]
    wide = body.startswith((b"\xff\xfe", b"\xfe\xff"))
    choices = ["utf-16"] if wide else ["utf-8-sig", "cp949"]
    for encoding in choices:
        try:
            text = body.decode(encoding)
        except UnicodeDecodeError:
            continue
        # 겹쳐 붙은 BOM은 첫 제목에 남기지 않는다.
        text = text.lstrip("\ufeff")
        if "\x00" in text:
            break
        # 파일 맨 끝의 Ctrl-Z는 도스 시절의 끝 표시다. 마지막 글자로만 남아 있으면 행이 아니다.
        text = text.removesuffix("\x1a")
        if not text.strip():
            raise UnusableFile(
                Say("빈 파일입니다.", "The file is empty."),
                Say(
                    "제목과 행이 들어 있는 파일을 올리세요.",
                    "Upload a file with a header and rows.",
                ),
            )
        return text, "utf-8" if encoding == "utf-8-sig" else encoding
    raise UnusableFile(
        Say("CSV로 읽을 수 없는 파일입니다.", "This file can't be read as CSV."),
        Say(
            "엑셀 파일이라면 'CSV UTF-8(쉼표로 분리)' 형식으로 저장한 뒤 올리세요.",
            "If it's an Excel file, save it as 'CSV UTF-8 (Comma delimited)', then upload it.",
        ),
    )


def _refuse_binary(body: bytes) -> None:
    """표가 든 파일이 아닌 바이너리를 첫 바이트 표식으로 거절한다. 내용은 풀어 보지 않는다."""
    if body.startswith(b"PK\x03\x04"):
        # .xlsx는 xl/라는 이름이 든 ZIP이다.
        if b"xl/" in body[:4096]:
            raise UnusableFile(
                Say(
                    "엑셀 .xlsx 파일은 CSV로 읽을 수 없습니다.",
                    "Excel .xlsx files can't be read as CSV.",
                ),
                Say(
                    "엑셀에서 'CSV UTF-8(쉼표로 분리)' 형식으로 저장한 뒤 올리세요.",
                    "In Excel, save it as 'CSV UTF-8 (Comma delimited)', then upload it.",
                ),
            )
        raise UnusableFile(
            Say(
                "ZIP 압축 파일이나 워드 .docx, 한글 .hwpx 문서는 CSV로 읽을 수 없습니다.",
                "ZIP files and documents such as .docx and .hwpx can't be read as CSV.",
            ),
            Say(
                "압축을 풀어 CSV 파일을 올리거나, 문서의 표를 CSV로 저장한 뒤 올리세요.",
                "Unzip it and upload the CSV file, or save the document's table as CSV and "
                "upload that.",
            ),
        )
    for magic, message, what_to_do in _BINARIES:
        if body.startswith(magic):
            raise UnusableFile(message, what_to_do)


def _sep_delimiter(text: str) -> Delimiter | None:
    """첫 줄이 엑셀의 구분 기호 표시면 그 기호를 돌려준다."""
    first = text.split("\n", 1)[0].split("\r", 1)[0]
    if (found := _SEP_LINE.fullmatch(first)) is not None:
        return cast(Delimiter, found.group(1))
    return None


#: 따옴표로 감싼 칸 하나. 안의 따옴표는 두 번 적는다.
_QUOTED = re.compile(r'"[^"]*(?:""[^"]*)*"')


def _spaces_around_quotes(text: str, delimiter: Delimiter) -> str:
    """따옴표로 감싼 칸 앞뒤의 빈칸을 뺀다. 칸 안과 감싸지 않은 칸의 빈칸은 그대로 둔다."""
    if ' "' not in text and '\t"' not in text and '" ' not in text and '"\t' not in text:
        return text
    gap = "[" + " \t".replace(delimiter, "") + "]"
    end_of_cell = f"(?:[{re.escape(delimiter)}\r\n]|\\Z)"
    # 뺄 빈칸은 칸의 처음이나 끝에 있는 따옴표 곁에만 있다. 없으면 글자마다 훑지 않는다.
    before = re.compile(rf'(?:\A|[{re.escape(delimiter)}\r\n]){gap}+"')
    after = re.compile(rf'"{gap}+{end_of_cell}')
    if before.search(text) is None and after.search(text) is None:
        return text
    rest_of_cell = re.compile(f"{gap}*{end_of_cell}")
    # 큰 파일에서 글자마다 목록에 담으면 메모리를 많이 써서, 뺄 빈칸 사이의 토막만 담는다.
    kept: list[str] = []
    copied = 0
    index = 0
    field_start = True
    quoted = False
    after_quote = False
    while index < len(text):
        char = text[index]
        if quoted:
            index += 1
            if char == '"':
                if text[index : index + 1] == '"':
                    index += 1
                else:
                    quoted = False
                    after_quote = True
            continue
        if char in " \t" and char != delimiter and (field_start or after_quote):
            end = index
            while end < len(text) and text[end] in " \t" and text[end] != delimiter:
                end += 1
            following = text[end : end + 1]
            if (
                field_start
                and following == '"'
                and _wraps_the_cell(text, end, delimiter, rest_of_cell)
            ) or (after_quote and following in ("", delimiter, "\r", "\n")):
                kept.append(text[copied:index])
                copied = index = end
                continue
            index = end
            field_start = False
            after_quote = False
            continue
        index += 1
        if char == '"' and field_start:
            quoted = True
            field_start = False
        elif char == delimiter or char in "\r\n":
            field_start = True
            after_quote = False
        else:
            field_start = False
            after_quote = False
    kept.append(text[copied:])
    return "".join(kept)


def _wraps_the_cell(
    text: str, start: int, delimiter: Delimiter, rest_of_cell: re.Pattern[str]
) -> bool:
    """`start`의 따옴표를 여는 따옴표로 읽어도 되는지. 아니면 앞의 빈칸째 글자 그대로 둔다."""
    wrapped = _QUOTED.match(text, start)
    if wrapped is None or rest_of_cell.match(text, wrapped.end()) is None:
        return False
    # 줄을 넘거나 구분 기호로 시작하면, 따로 적힌 따옴표 둘(같음표 등)일 수 있다.
    # 한 칸으로 읽으면 줄이나 칸이 말없이 합쳐진다.
    inside = wrapped[0][1:-1]
    return (
        "\n" not in inside
        and "\r" not in inside
        and not inside.lstrip(" \t".replace(delimiter, "")).startswith(delimiter)
    )


def _quotes_aligned(text: str, delimiter: Delimiter) -> bool:
    """따옴표가 칸의 처음과 끝에만 있는가. 표본 끝의 열린 따옴표는 둔다."""
    quoted = False
    field_start = True
    index = 0
    while index < len(text):
        char = text[index]
        if quoted:
            if char == '"':
                following = text[index + 1 : index + 2]
                if following == '"':
                    index += 2
                    continue
                if following and following not in (delimiter, "\r", "\n"):
                    return False
                quoted = False
        elif char == '"':
            if not field_start:
                return False
            quoted = True
            field_start = False
        else:
            field_start = char in (delimiter, "\r", "\n")
        index += 1
    return True


def _guess_delimiter(text: str) -> Delimiter:
    """앞의 몇 줄에서 칸 수가 고르고 따옴표가 맞는 것을 고른다."""
    # 빈 줄은 행이 아니므로, 제목 줄이 표본에 들도록 빈 줄을 빼고 본다.
    lines = [line for line in text.splitlines(keepends=True) if line.strip()]
    head = "".join(lines[:_LOOK_LINES])

    def score(delimiter: Delimiter) -> tuple[float, int, int]:
        sample = _spaces_around_quotes(head, delimiter)
        widths = [
            len(cells)
            for cells in csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter)
            if any(cell.strip() for cell in cells)
        ]
        if not widths or widths[0] < 2:
            return 0.0, 0, 0
        consistent = sum(w == widths[0] for w in widths) / len(widths)
        return consistent, int(_quotes_aligned(sample, delimiter)), widths[0]

    try:
        return max(DELIMITERS, key=score)
    except csv.Error:
        # 까닭은 전체를 읽을 때 알린다.
        return ","


def open_csv(body: bytes, delimiter: Delimiter | None = None) -> CsvFile:
    text, encoding = read_text(body)
    marker = _sep_delimiter(text)
    if marker is not None:
        # 표시가 알려 준 구분 기호를 쓰되, 부른 쪽이 정해 준 것이 이긴다.
        return CsvFile(text, encoding, delimiter or marker, sep_line=True)
    return CsvFile(text, encoding, delimiter or _guess_delimiter(text[:1_000_000]))


def measure(file: CsvFile) -> Shape:
    """끝까지 한 번 읽어 제목과 열의 수를 정한다."""
    records = file.records()
    header = next(records, None)
    if header is None:
        raise UnusableFile(
            Say("빈 파일입니다.", "The file is empty."),
            Say("제목과 행이 들어 있는 파일을 올리세요.", "Upload a file with a header and rows."),
        )
    titles = [" ".join(cell.split()) for cell in header.cells]
    if len(titles) > MOST_COLUMNS:
        raise UnusableFile(
            Say(
                f"컬럼이 {MOST_COLUMNS}개를 넘습니다.",
                f"There are more than {MOST_COLUMNS} columns.",
            ),
            Say(
                "구분 기호를 확인하거나 컬럼을 나누어 올리세요.",
                "Check the delimiter, or split the columns into separate files.",
            ),
        )
    if any(len(title) > LONGEST_TITLE for title in titles):
        raise UnusableFile(
            Say(
                f"제목이 {LONGEST_TITLE:,}자를 넘는 컬럼이 있습니다.",
                f"A column title is longer than {LONGEST_TITLE:,} characters.",
            ),
            Say("첫 줄이 제목인지 확인하세요.", "Check that the first line is the header."),
        )
    # 제목은 누구에게나 보이고 여러 곳에 남는다. 번호가 거기에 들어가지 않게 한다.
    if any(numbers.look(title) for title in titles):
        raise no_titles()
    blanks = [i for i, title in enumerate(titles) if not title]
    filled = dict.fromkeys(blanks, 0)
    rows = 0
    for _, cells in records:
        rows += 1
        for i in blanks:
            if i < len(cells) and cells[i].strip():
                filled[i] += 1
    width = len(titles)
    while width and not titles[width - 1] and filled[width - 1] <= rows * (1 - _EMPTY_SHARE):
        width -= 1
    if not width or not rows:
        raise UnusableFile(
            Say("제목 아래에 행이 없습니다.", "There are no rows below the header."),
            Say(
                "첫 줄에 제목을, 그 아래에 행을 넣어 올리세요.",
                "Put the header on the first line and the rows below it, then upload it.",
            ),
        )
    untitled = tuple(i for i in blanks if i < width and filled[i])
    return Shape(tuple(titles[:width]), len(titles), untitled, rows)


def read_rows(
    file: CsvFile, shape: Shape, *, drop_empty_tail: bool, fill_short: bool
) -> Iterator[Row]:
    """제목 아래의 행. 칸 수가 맞지 않으면 까닭을 적는다."""
    width = len(shape.titles)
    records = file.records()
    next(records)
    for line, cells in records:
        misfit: Misfit | None = None
        if len(cells) > width:
            if any(cell.strip() for cell in cells[width:]):
                misfit = "long"
            elif len(cells) > shape.header_cells and not drop_empty_tail:
                misfit = "empty_tail"
            else:
                cells = cells[:width]
        elif len(cells) < width:
            if fill_short:
                cells = cells + [""] * (width - len(cells))
            else:
                misfit = "short"
        yield Row(line, cells, misfit)
