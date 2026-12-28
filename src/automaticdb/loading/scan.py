"""처음 온 행을 훑어, 사람이 고르기 전에 채워 둘 것을 찾는다. 값은 남기지 않는다.

번호의 모양이 나온 컬럼은 칸 하나가 아니라 컬럼 전체도 본다. 열세 자리 금액은 주민등록번호와
모양이 같을 수 있기 때문이다. 그래도 답은 사람이 한다. 가리지 않아도 되는 쪽으로 잘못 보면 원래
번호가 그대로 저장되고, 금액에 사람의 번호가 한둘 섞인 것은 가려내지 못한다. 회사의 번호도 같은
까닭으로 말하지 않는다.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal, TypedDict

from automaticdb.loading import numbers
from automaticdb.loading.naming import is_code
from automaticdb.loading.values import ColumnType, Guess

# 전화번호는 있는 국번만 본다. 앞을 0으로 채운 번호는 전화번호가 아니다.
_CONTACT = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"|(?<![0-9-])0(?:2|50[2-8]|1[016-9]|3[1-3]|4[1-4]|5[0-5]|6[1-4]|[78]0)"
    r"[-. ]?[0-9]{3,4}[-. ]?[0-9]{4}(?![0-9-])"
)
#: 연락처는 칸의 앞쪽에서만 찾는다. 긴 칸을 끝까지 보면 길이의 제곱만큼 느려진다.
_CONTACT_WITHIN = 200

#: 값이 이만큼은 있어야 판단한다. 숫자는 서로 다른 값이 이만큼이어야 한다.
_ENOUGH = 20
#: 이만큼까지만 본다. 컬럼이 많거나 행이 길어도 메모리를 채우거나 오래 걸리지 않는다.
_LOOKED = 1000
#: 길이가 모두 같고 이보다 짧지 않은 숫자는 우편번호 같은 번호이거나, 붙여 쓴 날짜다. 다음에 앞이
#: 0인 것이 오면 숫자로는 넣지 못한다.
_CODE_LENGTH = 4
#: 금액은 자릿수가 고르지 않다.
_AMOUNT_LENGTHS = 5
#: 길이가 같은 값 가운데 번호의 모양인 것이 이보다 많으면 우연이 아니다. 금액이면 3% 남짓이다.
_MOST_BY_CHANCE = 0.1

# 앞에 0이 붙은 것은 번호이지 금액이 아니다.
_WHOLE = re.compile("0|-?[1-9][0-9]*")
#: 이보다 길지 않은 정수는 정수 타입에 늘 들어간다.
_SHORT = 18
#: 숫자로 바꾸었다가 다시 적어도 그대로인 것. `7.`이나 `-0`은 다르게 적힌다.
_SAME_NUMBER = re.compile(r"(?!-0(?:\.0*)?$)-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")

#: 번호의 모양이 나왔는데, 자릿수가 고르지 않은 숫자에서 우연히 나온 것으로 보이면 amount다.
Number = Literal["found", "amount"]


def has_contact(text: str) -> bool:
    """이메일이나 전화번호의 모양이 있는가."""
    return len(text) >= 6 and _CONTACT.search(text, 0, _CONTACT_WITHIN) is not None


class Seen(TypedDict):
    """컬럼 하나를 훑어 알게 된 것. 값도, 값의 수도 싣지 않는다."""

    #: 지금까지 온 조각을 모두 훑었는가. 나눠 올린 조각은 행이 오기 전에 묻는다.
    all: bool
    #: 훑은 값이 모두 들어가는 타입. 글자는 늘 되므로 적지 않는다.
    fits: list[ColumnType]
    #: 그 가운데 권하는 것. 권할 만큼 보지 못했으면 비어 있다.
    type: ColumnType | None
    #: 숫자로 바꾸었다가 다시 적어도 모두 그대로인가. `7.`이나 `-0`은 다르게 적힌다.
    same: bool
    #: 연락처의 모양이 하나라도 있다.
    contacts: bool
    number: Number | None


@dataclass
class ColumnScan:
    """컬럼 하나를 훑는다."""

    guess: Guess = field(default_factory=Guess)
    filled: int = 0
    #: 번호의 모양이 나왔는가.
    found: bool = False
    _has_contact: bool = False
    #: 서로 다른 값의 해시. 다 차면 더 모으지 않는다.
    _values: set[int] = field(default_factory=set)
    #: 모두 정수인 동안, 길이마다 값의 수와 그 가운데 번호의 모양인 수.
    _lengths: Counter[int] = field(default_factory=Counter)
    _shaped: Counter[int] = field(default_factory=Counter)
    _all_whole: bool = True
    #: 숫자로 바꾸어도 모두 그대로 적히는가.
    _all_same: bool = True
    #: 글자인 것이 분명해, 번호의 모양 말고는 더 볼 것이 없다.
    _is_settled: bool = False

    def see(self, text: str) -> None:
        if self._is_settled:
            self.found = self.found or numbers.look(text) is not None
            return
        plain = text.strip()
        if not plain:
            return
        self.filled += 1
        is_whole = self._all_whole and _WHOLE.fullmatch(plain) is not None
        # 정수만 오던 컬럼에 짧은 정수가 또 오면 짐작이 바뀌지 않는다.
        if not is_whole or self.filled == 1 or len(plain) > _SHORT:
            self.guess.see(plain)
        shaped = numbers.look(plain) is not None
        self.found |= shaped
        if self.filled <= _LOOKED and not self._has_contact:
            self._has_contact = not shaped and has_contact(plain)
        if len(self._values) < _LOOKED:
            self._values.add(hash(plain))
        if self._all_whole:
            size = len(plain.lstrip("-"))
            self._lengths[size] += 1
            self._shaped[size] += shaped
            self._all_whole = is_whole
        if self._all_same and not is_whole:
            self._all_same = _SAME_NUMBER.fullmatch(plain) is not None
        self._is_settled = self.filled >= _LOOKED and not self._all_whole and not self.guess.is_open

    @property
    def _is_amount(self) -> bool:
        return (
            self._all_whole
            and len(self._values) >= _ENOUGH
            and len(self._lengths) >= _AMOUNT_LENGTHS
            and all(n <= self._lengths[size] * _MOST_BY_CHANCE for size, n in self._shaped.items())
        )

    def _choose_type(self, title: str) -> ColumnType | None:
        """권할 타입. 다음에 올 값이 들어가지 않으면 그 행이 빠지므로, 넉넉히 보았을 때만 권한다."""
        kind = self.guess.answer(seen=self.filled)
        if kind == "text" or self.filled < _ENOUGH or (self.found and not self._is_amount):
            return None
        if kind in ("bigint", "numeric"):
            is_fixed = (
                self._all_whole and len(self._lengths) == 1 and min(self._lengths) >= _CODE_LENGTH
            )
            if is_fixed or is_code(title) or len(self._values) < _ENOUGH or not self._all_same:
                return None
        # 시간대가 붙은 시각은 서버의 시간대로 옮겨져, 적힌 날짜와 시간대가 남지 않는다.
        return None if kind == "timestamptz" else kind

    def result(self, title: str) -> Seen:
        number: Number | None = None
        if self.found:
            number = "amount" if self._is_amount else "found"
        return {
            "all": True,
            "fits": self.guess.left,
            "type": self._choose_type(title),
            "same": self._all_same,
            "contacts": self._has_contact,
            "number": number,
        }


def merge(before: Seen | None, now: Seen | None, *, is_first: bool = False) -> Seen | None:
    """다른 조각에서 본 것과 합친다. 하나라도 어긋나면 넓은 쪽을 따른다.

    `is_first`는 앞에 온 조각이 없다는 뜻이다. 앞에 왔는데 훑은 것이 없으면, 모두 본 것이 아니다.
    """
    if before is None or now is None:
        one = before or now
        return one if one is None or is_first else {**one, "all": False}
    fits = [kind for kind in before["fits"] if kind in now["fits"]]
    found = {before["number"], now["number"]}
    return {
        "all": before["all"] and now["all"],
        "fits": fits,
        "type": next((k for k in (before["type"], now["type"]) if k in fits), None),
        # 앞선 판이 훑어 둔 것에는 없다.
        "same": before.get("same", False) and now["same"],
        "contacts": before["contacts"] or now["contacts"],
        "number": "found" if "found" in found else "amount" if "amount" in found else None,
    }
