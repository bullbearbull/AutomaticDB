"""올린 파일을 끝까지 읽어, 넣기 전에 사람이 볼 것을 모은다. 아무것도 저장하지 않는다."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from automaticdb.loading import numbers
from automaticdb.loading.csv_file import CsvFile, Misfit, Shape, measure, no_titles, read_rows
from automaticdb.loading.values import ColumnType, Guess

_SAMPLES = 3
_LONGEST_SAMPLE = 80
#: 알려 줄 줄 번호의 수.
_LINES = 10
_SHOWN_MISFITS = 5

#: 앞자리 0이나 모양이 뜻을 갖는 것. 숫자처럼 생겼어도 글자로 둔다.
_CODE_TITLE = re.compile("번호|코드|사번|(^|[^a-z])(no|id|code)([^a-z]|$)", re.IGNORECASE)
#: userId처럼 대문자로 이어 붙인 Id, Code, No. video처럼 낱말 속에 든 id와 구별한다.
_CODE_TITLE_CAMEL = re.compile("[a-z](Id|ID|Code|CODE|No|NO)(?![a-z])")
_MONEY = re.compile(
    r"[+-]?[₩￦$€¥£]?\s*[+-]?[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?\s*원?"
    r"|[₩￦$€¥£]\s*[0-9.]+"
    r"|[+-]?[0-9]+(\.[0-9]+)?원"
)
_CONTACT = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"|(?<![0-9-])0[0-9]{1,2}[-. ]?[0-9]{3,4}[-. ]?[0-9]{4}(?![0-9-])"
)
#: 연락처는 칸의 앞쪽에서만 찾는다. 긴 칸을 끝까지 보면 길이의 제곱만큼 느려진다.
_CONTACT_WITHIN = 200


def _has_contact(text: str) -> bool:
    return _CONTACT.search(text, 0, _CONTACT_WITHIN) is not None


def show(text: str) -> str:
    """화면에 보기로 띄울 값. 번호는 가린다."""
    text = numbers.hide_inside(text.strip())
    return text if len(text) <= _LONGEST_SAMPLE else text[:_LONGEST_SAMPLE] + "…"


@dataclass
class _ColumnLook:
    title: str
    guess: Guess = field(default_factory=Guess)
    filled: int = 0
    samples: list[str] = field(default_factory=list)
    #: 칸 전체가 신분 번호의 모양인 칸과, 글 속에 든 칸.
    found: Counter[str] = field(default_factory=Counter)
    found_line: int | None = None
    contacts: int = 0
    money: int = 0
    #: 같은 값이 나올 때까지만 모은다.
    seen: set[int] | None = field(default_factory=set)

    def see(self, text: str, line: int) -> None:
        plain = text.strip()
        if not plain:
            return
        self.filled += 1
        self.guess.see(plain)
        if len(self.samples) < _SAMPLES:
            sample = show(plain)
            if sample not in self.samples:
                self.samples.append(sample)
        kind = numbers.look(plain)
        if kind is not None:
            self.found[kind] += 1
            self.found_line = self.found_line or line
        elif len(plain) >= 6 and _has_contact(plain):
            self.contacts += 1
        elif _MONEY.fullmatch(plain):
            self.money += 1
        if self.seen is not None:
            size = len(self.seen)
            self.seen.add(hash(plain))
            if len(self.seen) == size:
                self.seen = None

    def describe(self, index: int, rows: int) -> dict[str, Any]:
        replacement = numbers.propose(self.title)
        kind: ColumnType = self.guess.answer(seen=self.filled)
        if replacement or (
            kind in ("bigint", "numeric")
            and (_CODE_TITLE.search(self.title) or _CODE_TITLE_CAMEL.search(self.title))
        ):
            kind = "text"
        return {
            "index": index,
            "title": self.title,
            "type": kind,
            "filled": self.filled,
            # 값이 하나도 없으면 고유하다고 답하지 않는다. 화면은 이것을 키로 고른다.
            "unique": self.seen is not None and 0 < self.filled == rows,
            "samples": ["[가림]"] if replacement and self.samples else self.samples,
            "replacement": replacement,
            "numbers": {"whole": self.found["whole"], "inside": self.found["inside"]},
            "numbers_line": self.found_line,
            "contacts": self.contacts,
            "money": self.money,
        }


def inspect(file: CsvFile, *, drop_empty_tail: bool, fill_short: bool) -> dict[str, Any]:
    shape = measure(file)
    if any(_has_contact(title) for title in shape.titles):
        raise no_titles()
    columns = [_ColumnLook(title) for title in shape.titles]
    misfits: Counter[Misfit] = Counter()
    lines: list[int] = []
    shown: list[dict[str, Any]] = []
    broken: list[int] = []
    broken_cells = 0
    for line, cells, misfit in read_rows(
        file, shape, drop_empty_tail=drop_empty_tail, fill_short=fill_short
    ):
        if misfit is not None:
            misfits[misfit] += 1
            if len(lines) < _LINES:
                lines.append(line)
            if len(shown) < _SHOWN_MISFITS:
                shown.append({"line": line, "why": misfit, "cells": _shown_cells(shape, cells)})
            continue
        for column, cell in zip(columns, cells, strict=True):
            if cell:
                column.see(cell, line)
                if "\n" in cell or "\r" in cell:
                    broken_cells += 1
                    if len(broken) < _LINES and line not in broken:
                        broken.append(line)
    return {
        "encoding": file.encoding,
        "delimiter": file.delimiter,
        "rows": shape.rows,
        "blank_lines": file.blank_lines,
        "misaligned": {
            "count": misfits.total(),
            "by_reason": dict(misfits),
            "lines": lines,
            "rows": shown,
        },
        "line_breaks": {"cells": broken_cells, "lines": broken},
        "untitled": list(shape.untitled),
        "columns": [
            column.describe(i, shape.rows - misfits.total()) for i, column in enumerate(columns)
        ],
    }


def _shown_cells(shape: Shape, cells: Iterable[str]) -> list[str]:
    """제목 밑에 맞춰 놓고 보여 줄 값. 밀린 줄이면 어느 칸이 번호인지 알 수 없어 모양으로 가린다."""
    return [show(cell) for cell in cells][: len(shape.titles) + 5]
