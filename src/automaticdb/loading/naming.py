"""제목을 보고 아는 것. DB에 쓸 이름을 권하고, 숫자가 아니라 번호인지 가린다."""

from __future__ import annotations

import re
import unicodedata

_FIRST = "g kk n d tt r m b pp s ss - j jj ch k t p h".split()  # noqa: SIM905
_MIDDLE = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()  # noqa: SIM905
_LAST = "- k k k n n n t l k m l l l p l m p p t t ng t t k t p t".split()  # noqa: SIM905
_LONGEST = 63

#: 앞자리 0이나 모양이 뜻을 갖는 것. 숫자처럼 생겼어도 글자로 둔다.
_CODE = re.compile("번호|코드|사번|(^|[^a-z])(no|id|code)([^a-z]|$)", re.IGNORECASE)
#: userId처럼 대문자로 이어 붙인 Id, Code, No. video처럼 낱말 속에 든 id와 구별한다.
_CODE_CAMEL = re.compile("[a-z](Id|ID|Code|CODE|No|NO)(?![a-z])")


def is_code(title: str) -> bool:
    return bool(_CODE.search(title) or _CODE_CAMEL.search(title))


def _syllable(char: str) -> str:
    index = ord(char) - 0xAC00
    if not 0 <= index < 11172:
        return char
    parts = _FIRST[index // 588], _MIDDLE[index % 588 // 28], _LAST[index % 28]
    return "".join(part for part in parts if part != "-")


def propose_name(title: str, taken: set[str], fallback: str) -> str:
    """`taken`과 겹치지 않는 DB 이름. 한글은 소리 나는 글자로 옮겨 적는다."""
    spelled = "".join(_syllable(char) for char in unicodedata.normalize("NFC", title))
    plain = unicodedata.normalize("NFKD", spelled).encode("ascii", "ignore").decode().lower()
    name = re.sub("[^a-z0-9]+", "_", plain).strip("_")
    name = re.sub("^[^a-z]+", "", name)[: _LONGEST - 4].rstrip("_") or fallback
    chosen, n = name, 2
    while chosen in taken:
        chosen, n = f"{name}_{n}", n + 1
    return chosen
