"""모양이 맞지 않는 요청을 알리는 말."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from automaticdb.access.change import UNUSABLE_NAME
from automaticdb.loading.plan import BAD_TABLE
from automaticdb.web.envelope import ApiError


def explain(first: Mapping[str, Any], location: tuple[int | str, ...]) -> ApiError:
    """pydantic이 찾은 첫 잘못. 받은 값은 그대로 돌려주지 않고 어디가 틀렸는지만 알린다."""
    where = _where(location)
    if first["type"] == UNUSABLE_NAME:
        return ApiError(
            "invalid_request",
            "쓸 수 없는 이름입니다.",
            where=where,
            what_to_do="한 글자 이상 적고, 이어 붙인 이모지, 줄바꿈, 보통이 아닌 빈칸은 빼세요.",
            retry="after_fix",
        )
    if first["type"] == BAD_TABLE:
        # 이쪽이 미리 적어 둔 문구다. 받은 값은 들어 있지 않다.
        return ApiError(
            "invalid_request",
            first["ctx"]["message"],
            where=where,
            what_to_do="알려 준 것을 고쳐서 다시 보내세요.",
            retry="after_fix",
        )
    return unreadable(where)


def unreadable(where: str | None) -> ApiError:
    return ApiError(
        "invalid_request",
        "요청의 모양이 맞지 않습니다.",
        where=where,
        what_to_do="GET /v1/openapi.json 에서 요청의 모양을 확인하세요.",
        retry="after_fix",
    )


def _where(location: tuple[int | str, ...]) -> str | None:
    """`("where", 0, "op")`를 `where[0].op`로 적는다."""
    text = ""
    for part in location:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else str(part)
    return text or None
