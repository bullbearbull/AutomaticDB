"""모양이 맞지 않는 요청을 알리는 말."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from automaticdb.access.change import UNUSABLE_NAME
from automaticdb.loading.plan import BAD_TABLE
from automaticdb.say import Say
from automaticdb.web.envelope import ApiError


def explain(first: Mapping[str, Any], location: tuple[int | str, ...]) -> ApiError:
    """pydantic이 찾은 첫 잘못. 받은 값은 그대로 돌려주지 않고 어디가 틀렸는지만 알린다."""
    where = _where(location)
    if first["type"] == UNUSABLE_NAME:
        return ApiError(
            "invalid_request",
            Say("사용할 수 없는 이름입니다.", "This name can't be used."),
            where=where,
            what_to_do=Say(
                "한 글자 이상 입력하세요. 여러 개를 이어 붙인 이모지, 줄바꿈, 특수한 공백은 "
                "사용할 수 없습니다.",
                "Enter at least one character. Combined emoji, line breaks, and special spaces "
                "aren't allowed.",
            ),
            retry="after_fix",
        )
    if first["type"] == BAD_TABLE:
        # 이쪽이 미리 적어 둔 문구다. 받은 값은 들어 있지 않다.
        return ApiError(
            "invalid_request",
            Say(first["ctx"]["message"], first["ctx"]["in_english"]),
            where=where,
            what_to_do=Say("고쳐서 다시 시도하세요.", "Fix this and try again."),
            retry="after_fix",
        )
    return unreadable(where)


def unreadable(where: str | None) -> ApiError:
    return ApiError(
        "invalid_request",
        Say("요청 형식이 올바르지 않습니다.", "The request isn't in the right format."),
        where=where,
        what_to_do=Say(
            "입력한 내용을 확인하세요. 요청 형식은 GET /v1/openapi.json에 있습니다.",
            "Check what you entered. The request format is at GET /v1/openapi.json.",
        ),
        retry="after_fix",
    )


def _where(location: tuple[int | str, ...]) -> str | None:
    """`("where", 0, "op")`를 `where[0].op`로 적는다."""
    text = ""
    for part in location:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else str(part)
    return text or None
