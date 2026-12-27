"""파일의 행을 하나씩 검사하고, 번호를 가려 대기 표에 넣을 모양으로 바꾼다."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import NamedTuple

from automaticdb.loading import numbers
from automaticdb.loading.csv_file import CsvFile, Shape, read_rows
from automaticdb.loading.plan import Reading
from automaticdb.loading.sealing import BatchSeal
from automaticdb.loading.values import ColumnType, fits, tidy

CHUNK = 2000
#: 키의 칸을 모두 더한 바이트. PostgreSQL의 키는 2,704바이트까지 담는다.
_LONGEST_KEY = 2400


@dataclass(frozen=True)
class Target:
    """받은 열 하나를 넣을 컬럼."""

    index: int
    title: str
    name: str
    type: ColumnType
    is_key: bool
    required: bool
    replacement: str | None


class Staged(NamedTuple):
    line: int
    cells: list[str | None] | None
    sealed: list[bytes | None] | None
    error: str | None
    error_column: str | None


class NumbersFound(Exception):
    """사람이 답하지 않은 컬럼에 신분 번호의 모양이 있다."""

    def __init__(self, target: Target, line: int) -> None:
        super().__init__(target.name)
        self.target = target
        self.line = line


def _check(target: Target, text: str | None) -> str | None:
    """이 칸의 오류."""
    if text is None:
        return "not_null_violation" if target.required or target.is_key else None
    return None if fits(text, target.type) else "cast_error"


def prepare(
    line: int, cells: Sequence[str | None], targets: list[Target], seal: BatchSeal | None
) -> Staged:
    """행 하나를 검사하고 번호를 가린다."""
    kept: list[str | None] = []
    sealed: list[bytes | None] = []
    wrong: tuple[str, str] | None = None
    key_bytes = 0
    for target in targets:
        cell = cells[target.index]
        text = None if cell is None else tidy(cell, target.type)
        if text is not None and target.replacement is None and numbers.look(text):
            raise NumbersFound(target, line)
        if wrong is None and (error := _check(target, text)) is not None:
            wrong = error, target.name
        if text is not None and target.is_key:
            key_bytes += len(text.encode())
            if wrong is None and key_bytes > _LONGEST_KEY:
                wrong = "cast_error", target.name
        secret = None
        if text is not None:
            hidden = numbers.replace(text, target.replacement)
            # 이미 가려서 온 값은 잠글 것이 없다.
            if hidden != text and seal is not None:
                secret = seal.seal(text)
            text = hidden
        kept.append(text)
        sealed.append(secret)
    if wrong is not None:
        return Staged(line, None, None, *wrong)
    return Staged(line, kept, sealed if any(sealed) else None, None, None)


def prepare_rows(
    file: CsvFile, shape: Shape, reading: Reading, targets: list[Target], seal: BatchSeal | None
) -> Iterator[list[Staged]]:
    rows = read_rows(
        file, shape, drop_empty_tail=reading.drop_empty_tail, fill_short=reading.fill_short
    )
    staged = (
        Staged(line, None, None, "misaligned_row", None)
        if misfit
        else prepare(line, cells, targets, seal)
        for line, cells, misfit in rows
    )
    while chunk := list(islice(staged, CHUNK)):
        yield chunk
