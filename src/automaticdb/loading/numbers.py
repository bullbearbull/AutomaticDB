"""주민등록번호처럼 원래 값을 저장하지 않는 번호를 찾고 바꾼다.

모양만 보므로 놓치는 것이 있다. 한글로 풀어 쓴 번호처럼 모양이 다른 것은 찾지 못한다. 그래서
사람이 컬럼을 골라 통째로 바꾸는 길을 함께 둔다.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

#: 받을 때 값을 어떻게 바꾸는가.
#:
#: `inside`는 글 속에 든 번호만 바꾸고, `keep`은 그런 번호가 아니라고 사람이 답한 것이다.
#: 나머지는 값 전체를 아래의 글로 바꾼다.
Replacement = Literal[
    "resident",
    "foreigner",
    "identity",
    "passport",
    "license",
    "card",
    "account",
    "other",
    "inside",
    "keep",
]

WHOLE: dict[str, str] = {
    "resident": "[주민등록번호]",
    "foreigner": "[외국인등록번호]",
    "identity": "[신분 번호]",
    "passport": "[여권번호]",
    "license": "[운전면허번호]",
    "card": "[카드번호]",
    "account": "[계좌번호]",
    "other": "[가림]",
}

#: 앞 여섯 자리는 생년월일이고, 다음 자리는 성별과 세기다. 뒤가 가려진 것도 찾는다.
_RESIDENT = re.compile(
    r"(?<![0-9])([0-9]{2})([0-9]{2})([0-9]{2})(?: ?[-–] ?|)([1-8*])[0-9*]{6}(?![0-9*])"
)
_CARD = re.compile(
    r"(?<![0-9-])(?:[2-6][0-9]{3}([ -]?)[0-9]{4}\1[0-9]{4}\1[0-9]{4}"
    r"|3[47][0-9]{2}([ -]?)[0-9]{6}\2[0-9]{5})(?![0-9-])"
)
_LICENSE = re.compile(r"(?<![0-9-])[0-9]{2}-[0-9]{2}-[0-9]{6}-[0-9]{2}(?![0-9-])")


def _is_birthday(month: str, day: str) -> bool:
    try:
        date(2000, int(month), int(day))
    except ValueError:
        return False
    return True


def _passes_luhn(text: str) -> bool:
    digits = [int(c) for c in reversed(text) if c.isdigit()]
    doubled = (d * 2 - 9 if d > 4 else d * 2 for d in digits[1::2])
    return (sum(digits[::2]) + sum(doubled)) % 10 == 0


def _name_resident(found: re.Match[str]) -> str:
    if not _is_birthday(found[2], found[3]):
        return found[0]
    return WHOLE["foreigner" if found[4] in "5678" else "resident"]


def _name_card(found: re.Match[str]) -> str:
    return WHOLE["card"] if _passes_luhn(found[0]) else found[0]


def hide_inside(text: str) -> str:
    """글 속에 든 번호를 종류의 이름으로 바꾼다. 없으면 받은 그대로다."""
    # 숫자가 열셋은 있어야 번호 하나가 된다. 대부분의 칸은 여기서 끝난다.
    if len(text) < 13:
        return text
    text = _RESIDENT.sub(_name_resident, text)
    text = _CARD.sub(_name_card, text)
    return _LICENSE.sub(WHOLE["license"], text)


Found = Literal["whole", "inside"]


def look(text: str) -> Found | None:
    """그런 번호의 모양이 있는가. 칸 전체가 번호인지, 글 속에 들었는지도 가린다."""
    hidden = hide_inside(text)
    if hidden == text:
        return None
    return "whole" if hidden.strip() in WHOLE.values() else "inside"


def replace(text: str, how: str | None) -> str:
    if how in WHOLE:
        return WHOLE[how]
    return hide_inside(text) if how == "inside" else text


#: 제목에 이런 말이 있으면 값 전체를 바꾸기를 먼저 골라 둔다.
_TITLES = (
    (re.compile("외국인.*번호"), "foreigner"),
    (re.compile("주민.*번호"), "resident"),
    (re.compile("여권"), "passport"),
    (re.compile("면허.*번호"), "license"),
    (re.compile("통관.*(번호|부호)"), "identity"),
    (re.compile("카드.*번호"), "card"),
    (re.compile("계좌"), "account"),
)


def propose(title: str) -> str | None:
    plain = title.replace(" ", "")
    return next((kind for pattern, kind in _TITLES if pattern.search(plain)), None)
