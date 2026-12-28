"""사람에게 보이는 글. 한국어와 영어를 함께 적고, 답할 때 하나를 고른다."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Literal, NamedTuple

Language = Literal["ko", "en"]

#: 지금 답하는 요청의 언어.
_language: ContextVar[Language] = ContextVar("language", default="ko")


class Say(NamedTuple):
    ko: str
    en: str

    def __str__(self) -> str:
        return self.en if _language.get() == "en" else self.ko


def answer_in(accept_language: str | None) -> None:
    """이 요청에 답할 언어를 Accept-Language에서 고른다. 아는 언어가 없으면 한국어다."""
    for part in (accept_language or "").lower().split(","):
        match part.split(";")[0].strip().split("-")[0]:
            case "ko":
                break
            case "en":
                _language.set("en")
                return
    _language.set("ko")
