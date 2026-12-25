"""제목에서 DB에 쓸 이름을 권한다. 한글은 소리 나는 글자로 옮겨 적는다."""

from __future__ import annotations

import re
import unicodedata

_FIRST = "g kk n d tt r m b pp s ss - j jj ch k t p h".split()  # noqa: SIM905
_MIDDLE = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()  # noqa: SIM905
_LAST = "- k k k n n n t l k m l l l p l m p p t t ng t t k t p t".split()  # noqa: SIM905
_LONGEST = 63


def _syllable(char: str) -> str:
    index = ord(char) - 0xAC00
    if not 0 <= index < 11172:
        return char
    parts = _FIRST[index // 588], _MIDDLE[index % 588 // 28], _LAST[index % 28]
    return "".join(part for part in parts if part != "-")


def propose_name(title: str, taken: set[str], fallback: str) -> str:
    """`taken`과 겹치지 않는 이름."""
    spelled = "".join(_syllable(char) for char in unicodedata.normalize("NFC", title))
    plain = unicodedata.normalize("NFKD", spelled).encode("ascii", "ignore").decode().lower()
    name = re.sub("[^a-z0-9]+", "_", plain).strip("_")
    name = re.sub("^[^a-z]+", "", name)[: _LONGEST - 4].rstrip("_") or fallback
    chosen, n = name, 2
    while chosen in taken:
        chosen, n = f"{name}_{n}", n + 1
    return chosen
