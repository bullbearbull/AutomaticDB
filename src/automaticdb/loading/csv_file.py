"""사람이 올린 CSV를 칸으로 나눈다.

칸 수가 제목과 다른 줄은 값이 옆 열로 밀렸을 수 있다. 짐작해서 맞추지 않고 틀린 행으로 센다.
따옴표가 규칙에 맞지 않으면 거기서부터 어디까지가 한 행인지 알 수 없어 파일을 받지 않는다.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal, NamedTuple

from automaticdb.loading import numbers

Delimiter = Literal[",", "\t", ";", "|"]
DELIMITERS: tuple[Delimiter, ...] = (",", "\t", ";", "|")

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

    def __init__(self, message: str, what_to_do: str) -> None:
        super().__init__(message)
        self.message = message
        self.what_to_do = what_to_do


def no_titles() -> UnusableFile:
    return UnusableFile(
        "첫 줄에 제목이 아니라 번호나 연락처가 있습니다.",
        "첫 줄에 열의 제목을 적고, 그 아래에 행을 적어 올리세요.",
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
    #: 모두 빈 줄. 읽으면서 센다.
    blank_lines: int = field(default=0, init=False)

    def records(self) -> Iterator[Record]:
        reader = csv.reader(
            io.StringIO(self.text, newline=""), delimiter=self.delimiter, strict=True
        )
        self.blank_lines = 0
        line = 1
        try:
            for cells in reader:
                if any(cell.strip() for cell in cells):
                    yield Record(line, cells)
                else:
                    self.blank_lines += 1
                line = reader.line_num + 1
        except csv.Error as error:
            raise UnusableFile(
                f"{line}번째 줄에서 시작한 행의 따옴표가 맞지 않습니다. "
                "거기서부터는 어디까지가 한 행인지 알 수 없습니다.",
                "그 줄의 따옴표를 고쳐서 다시 올리세요. 값에 든 따옴표는 두 번 적습니다.",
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
    """글자로 바꾼다. 어느 인코딩인지도 돌려준다."""
    wide = body.startswith((b"\xff\xfe", b"\xfe\xff"))
    choices = ["utf-16"] if wide else ["utf-8-sig", "cp949"]
    for encoding in choices:
        try:
            text = body.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in text:
            break
        if not text.strip():
            raise UnusableFile("비어 있는 파일입니다.", "제목과 행이 든 파일을 올리세요.")
        return text, "utf-8" if encoding == "utf-8-sig" else encoding
    raise UnusableFile(
        "CSV로 읽을 수 없는 파일입니다.",
        "엑셀 파일이면 'CSV UTF-8(쉼표로 분리)'로 저장해서 올리세요.",
    )


def _guess_delimiter(text: str) -> Delimiter:
    """앞의 몇 줄에서 칸 수가 가장 고르게 많이 나오는 것을 고른다."""
    head = "".join(text.splitlines(keepends=True)[:_LOOK_LINES])

    def score(delimiter: Delimiter) -> tuple[float, int]:
        widths = [
            len(cells)
            for cells in csv.reader(io.StringIO(head, newline=""), delimiter=delimiter)
            if cells
        ]
        if not widths or widths[0] < 2:
            return 0.0, 0
        return sum(w == widths[0] for w in widths) / len(widths), widths[0]

    try:
        return max(DELIMITERS, key=score)
    except csv.Error:
        # 까닭은 전체를 읽을 때 알린다.
        return ","


def open_csv(body: bytes, delimiter: Delimiter | None = None) -> CsvFile:
    text, encoding = read_text(body)
    return CsvFile(text, encoding, delimiter or _guess_delimiter(text[:1_000_000]))


def measure(file: CsvFile) -> Shape:
    """끝까지 한 번 읽어 제목과 열의 수를 정한다."""
    records = file.records()
    header = next(records, None)
    if header is None:
        raise UnusableFile("비어 있는 파일입니다.", "제목과 행이 든 파일을 올리세요.")
    titles = [" ".join(cell.split()) for cell in header.cells]
    if len(titles) > MOST_COLUMNS:
        raise UnusableFile(
            f"열이 {MOST_COLUMNS}개를 넘습니다.", "구분 기호를 확인하거나 열을 나누어 올리세요."
        )
    if any(len(title) > LONGEST_TITLE for title in titles):
        raise UnusableFile(
            f"제목이 {LONGEST_TITLE:,}자를 넘는 열이 있습니다.", "첫 줄이 제목인지 확인하세요."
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
            "제목 줄 아래에 행이 없습니다.", "첫 줄에 제목을, 그 아래에 행을 적어 올리세요."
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
