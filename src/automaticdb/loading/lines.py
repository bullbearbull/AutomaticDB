"""프로그램이 보낸 NDJSON을 한 줄씩 읽어, 대기 표에 넣을 모양으로 바꾼다."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import zlib
from collections.abc import Iterable, Iterator
from itertools import islice

from automaticdb.loading import numbers
from automaticdb.loading.rows import CHUNK, NumbersFound, Staged, Target, prepare
from automaticdb.loading.scan import ColumnScan
from automaticdb.loading.sealing import BatchSeal
from automaticdb.say import Say

#: 압축을 푼 뒤의 크기. 조금만 보내고 메모리와 디스크를 채우지 못하게 한다.
MOST_UNPACKED = 1024 * 1024 * 1024
_LONGEST_LINE = 16 * 1024 * 1024

#: 이런 글자가 든 줄만 칸마다 다시 본다. DB에 글자로 적을 수 없는 것이다.
_SUSPECTS = (b"\\u0000", b"\\ud", b"\\uD")


class UnreadableLines(Exception):
    """받은 줄을 읽을 수 없다. 문구에 받은 값을 싣지 않는다."""

    def __init__(self, message: Say, what_to_do: Say, *, too_large: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.what_to_do = what_to_do
        self.too_large = too_large


class NumbersSeen(Exception):
    """사람이 답하지 않은 컬럼에 신분 번호의 모양이 있다. 행을 끝까지 보고 알린다."""

    def __init__(self, columns: list[str]) -> None:
        super().__init__()
        #: 보내는 쪽이 부르는 이름.
        self.columns = columns


class Body:
    """받은 본문의 줄. 압축했으면 풀면서 읽는다."""

    def __init__(self, body: bytes, *, gzipped: bool) -> None:
        plain = io.BytesIO(body)
        self._file: io.BufferedIOBase = gzip.GzipFile(fileobj=plain) if gzipped else plain
        self._left = MOST_UNPACKED
        self._held: bytes | None = None
        #: 더 읽을 수 없다. 뒤에 무엇이 있었는지 알 수 없다.
        self.broken = False

    def next(self) -> bytes | None:
        """다음 줄. 끝나면 None."""
        if self._held is not None:
            line, self._held = self._held, None
            return line
        if self.broken:
            return None
        self.broken = True
        line = self._read()
        self.broken = False
        return line or None

    def _read(self) -> bytes:
        try:
            line = self._file.readline(_LONGEST_LINE + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise UnreadableLines(
                Say("압축을 풀 수 없습니다.", "The body can't be decompressed."),
                Say(
                    "중간에 끊겼다면 본문 전체를 다시 보내세요.",
                    "If it was cut off, send the whole body again.",
                ),
            ) from error
        self._left -= len(line)
        if len(line) > _LONGEST_LINE:
            raise UnreadableLines(
                Say(
                    f"한 줄이 {_LONGEST_LINE // 1024 // 1024}MB를 넘습니다.",
                    f"A line is larger than {_LONGEST_LINE // 1024 // 1024} MB.",
                ),
                Say("한 줄에 한 행만 적으세요.", "Put one row on each line."),
                too_large=True,
            )
        if self._left < 0:
            raise UnreadableLines(
                Say("압축을 푼 크기가 1GB를 넘습니다.", "The decompressed size is over 1 GB."),
                Say("나누어 보내세요.", "Send it in parts."),
                too_large=True,
            )
        return line

    def give_back(self, line: bytes) -> None:
        """다음에 다시 읽게 돌려놓는다."""
        self._held = line


class Rows:
    """조각 하나의 행. 다 읽으면 수와 해시를 알 수 있다."""

    def __init__(self, bodies: Iterable[Body]) -> None:
        self._bodies = bodies
        self._hash = hashlib.sha256()
        self.count = 0

    @property
    def sha256(self) -> str:
        return self._hash.hexdigest()

    def __iter__(self) -> Iterator[bytes]:
        for body in self._bodies:
            while (line := body.next()) is not None:
                if line.startswith(b"{"):
                    # 다음 조각의 알림이다.
                    body.give_back(line)
                    return
                if not line.endswith(b"\n"):
                    line += b"\n"
                self._hash.update(line)
                self.count += 1
                yield line

    def skip(self) -> None:
        """남은 행을 버리고 다음 조각의 앞까지 간다."""
        for _ in self:
            pass


def _read_row(line: bytes, number: int, width: int) -> list[str | None]:
    try:
        # 바이트를 그대로 주면 UTF-8이 아닌 것도 읽는다.
        cells = json.loads(line.decode())
    except (ValueError, RecursionError) as error:
        raise _bad_row(number) from error
    if (
        type(cells) is not list
        or len(cells) != width
        or not all(cell is None or type(cell) is str for cell in cells)
    ):
        raise _bad_row(number)
    return cells


def _bad_row(number: int) -> UnreadableLines:
    return UnreadableLines(
        Say(
            f"{number}번째 행의 형식이 올바르지 않습니다.",
            f"Row {number} isn't in the right format.",
        ),
        Say(
            "한 줄에 한 행씩, columns의 순서대로 문자열이나 null만 담은 JSON 배열로 적으세요.",
            "Write one row per line as a JSON array of strings or nulls, in the order of columns.",
        ),
    )


def _storable(text: str) -> bool:
    if "\x00" in text:
        return False
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def prepare_lines(
    rows: Rows, width: int, targets: list[Target], seal: BatchSeal | None
) -> Iterator[list[Staged]]:
    """행을 검사하고 번호를 가린다. 줄 번호는 조각 안에서 몇 번째 행인가다."""

    def staged() -> Iterator[Staged]:
        for line in rows:
            cells = _read_row(line, rows.count, width)
            if any(suspect in line for suspect in _SUSPECTS):
                broken = next(
                    (t for t in targets if not _storable(cells[t.index] or "")),
                    None,
                )
                if broken is not None:
                    yield Staged(rows.count, None, None, "cast_error", broken.name)
                    continue
            try:
                row = prepare(rows.count, cells, targets, seal)
            except NumbersFound as found:
                # 이 행부터 끝까지 보고 한 번에 다 묻는다.
                asked = {t.index: t.title for t in targets if t.replacement is None}
                raise NumbersSeen(find_numbers(rows, width, asked, cells)) from found
            yield row

    ready = staged()
    while chunk := list(islice(ready, CHUNK)):
        yield chunk


def find_numbers(
    rows: Rows, width: int, names: dict[int, str], first: list[str | None] | None = None
) -> list[str]:
    """신분 번호의 모양이 든 컬럼의 이름. `names`에 적은 칸만 보고, 행은 끝까지 읽는다."""
    left = dict(names)

    def look(cells: list[str | None]) -> None:
        for index in [i for i in left if numbers.look(cells[i] or "")]:
            del left[index]

    if first is not None:
        look(first)
    for line in rows:
        look(_read_row(line, rows.count, width))
    return [name for index, name in names.items() if index not in left]


def scan_rows(rows: Rows, width: int, names: dict[int, str]) -> dict[str, ColumnScan]:
    """`names`에 적은 컬럼을 끝까지 훑는다."""
    scans = {index: ColumnScan() for index in names}
    for line in rows:
        cells = _read_row(line, rows.count, width)
        for index, scan in scans.items():
            if cell := cells[index]:
                scan.see(cell)
    return {name: scans[index] for index, name in names.items()}
