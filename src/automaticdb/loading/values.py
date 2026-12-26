"""글자로 받은 값이 타입에 들어가는가.

PostgreSQL에 맡기지 않고 먼저 본다. PostgreSQL은 소수를 말없이 반올림하고, 날짜에 붙은 시각과
앞자리 0을 말없이 버리고, `today`나 `NaN`도 값으로 받는다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Literal

#: 새 표의 컬럼에 쓰는 타입. 다음 파일에서 멈추지 않도록 길이와 자릿수를 정하지 않는다.
ColumnType = Literal["text", "bigint", "numeric", "date", "timestamp", "timestamptz", "boolean"]

#: DB가 알려 주는 이름과 이쪽에서 쓰는 이름.
FROM_DATABASE: dict[str, ColumnType] = {
    "text": "text",
    "bigint": "bigint",
    "numeric": "numeric",
    "date": "date",
    "timestamp without time zone": "timestamp",
    "timestamp with time zone": "timestamptz",
    "boolean": "boolean",
}

# 숫자는 `[0-9]`로 찾는다. `\d`는 전각 숫자와 다른 문자의 숫자도 받는다. 앞의 `+`와 0은 떼면
# 다른 값이 되므로(전화번호, 우편번호) 숫자로 보지 않는다.
_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,29})")
_NUMBER = re.compile(r"-?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]*)?|\.[0-9]+)")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})[T ]([0-9]{2}:[0-9]{2}(?::[0-9]{2})?)(?:\.([0-9]+))?"
    r"(Z|[+-](?:0[0-9]|1[0-5])(?:(?::[0-5][0-9](?::[0-5][0-9])?)|[0-5][0-9])?)?"
)
#: PostgreSQL의 숫자가 담는 자릿수보다 훨씬 작게 잡는다.
_LONGEST_NUMBER = 1000


def _is_integer(text: str) -> bool:
    return _INTEGER.fullmatch(text) is not None and -(2**63) <= int(text) < 2**63


def _is_number(text: str) -> bool:
    return len(text) <= _LONGEST_NUMBER and _NUMBER.fullmatch(text) is not None


def _is_date(text: str) -> bool:
    if _DATE.fullmatch(text) is None:
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _offset(text: str) -> timedelta:
    if text == "Z":
        return timedelta()
    body = text[1:].replace(":", "")
    hours, minutes, seconds = int(body[:2]), int(body[2:4] or 0), int(body[4:6] or 0)
    moved = timedelta(hours=hours, minutes=minutes, seconds=seconds)
    return moved if text[0] == "+" else -moved


def _is_time(text: str, *, zoned: bool) -> bool:
    found = _TIME.fullmatch(text)
    if found is None or (found[4] is not None) != zoned:
        return False
    # 소수점은 초 뒤에만 오고, 마이크로초 뒤의 자리는 0만 된다.
    fraction = found[3]
    if fraction is not None and (found[2].count(":") != 2 or fraction[6:].strip("0")):
        return False
    try:
        moment = datetime.fromisoformat(f"{found[1]}T{found[2]}")
    except ValueError:
        return False
    if not zoned:
        return True
    # 시간대를 옮겨도 날짜가 0001년부터 9999년 사이에 남아야 한다.
    try:
        moment - _offset(found[4] or "Z")
    except OverflowError:
        return False
    return True


_CHECKS: dict[ColumnType, Callable[[str], bool]] = {
    "text": lambda text: True,
    "bigint": _is_integer,
    "numeric": _is_number,
    "date": _is_date,
    "timestamp": lambda text: _is_time(text, zoned=False),
    "timestamptz": lambda text: _is_time(text, zoned=True),
    "boolean": lambda text: text.lower() in ("true", "false"),
}


def fits(text: str, kind: ColumnType) -> bool:
    """바꾸면서 잃는 것 없이 이 타입에 들어가는가."""
    return _CHECKS[kind](text)


def tidy(text: str, kind: ColumnType) -> str | None:
    """빈 칸은 빈 값으로 본다. 글자가 아닌 타입은 앞뒤의 빈칸을 뺀다."""
    if kind != "text":
        text = text.strip()
    return text or None


#: 넘겨받은 값이 모두 들어가는 것 가운데 앞의 것을 고른다.
_GUESSES: tuple[ColumnType, ...] = (
    "boolean",
    "bigint",
    "numeric",
    "date",
    "timestamptz",
    "timestamp",
)


class Guess:
    """값을 하나씩 보면서 타입을 짐작한다."""

    def __init__(self) -> None:
        self._left = list(_GUESSES)

    def see(self, text: str) -> None:
        plain = text.strip()
        # 빈 칸은 빈 값이라 짐작을 바꾸지 않는다.
        if not plain or not self._left:
            return
        self._left = [kind for kind in self._left if fits(plain, kind)]

    def answer(self, *, seen: int) -> ColumnType:
        return self._left[0] if self._left and seen else "text"
