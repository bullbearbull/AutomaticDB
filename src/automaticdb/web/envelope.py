"""모든 응답이 갖는 겉모양과 오류의 이름."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, Literal, NamedTuple

from fastapi.responses import JSONResponse

from automaticdb.say import Say

Retry = Literal["no", "later", "after_fix"]

_STATUS = {
    "invalid_request": 400,
    "column_not_available": 400,
    "not_authenticated": 401,
    "not_confirmed": 403,
    "out_of_scope": 403,
    "table_not_available": 404,
    "not_found": 404,
    "conflict": 409,
    "needs_confirmation": 409,
    "too_large": 413,
    "too_many_requests": 429,
    "internal_error": 500,
    "unavailable": 503,
}


class ApiError(Exception):
    """부른 쪽에 정해진 모양으로 알려 줄 오류.

    DB의 오류 문구와 받은 값은 싣지 않는다. 거기에 데이터의 값이 섞이기 때문이다.
    """

    def __init__(
        self,
        code: str,
        message: Say,
        *,
        where: str | None,
        what_to_do: Say,
        retry: Retry,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.where = where
        self.what_to_do = what_to_do
        self.retry = retry
        self.retry_after_s = retry_after_s


def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex}"


class Note(NamedTuple):
    code: str
    message: Say


def success(request_id: str, data: Any, notes: Sequence[Note] = ()) -> JSONResponse:
    return JSONResponse(
        {
            "request_id": request_id,
            "ok": True,
            "data": data,
            "notes": [{"code": note.code, "message": str(note.message)} for note in notes],
        },
        headers={"Cache-Control": "no-store"},
    )


def describe(error: ApiError) -> dict[str, Any]:
    return {
        "code": error.code,
        "message": str(error.message),
        "where": error.where,
        "what_to_do": str(error.what_to_do),
        "retry": error.retry,
    }


def failure(request_id: str, error: ApiError, status: int | None = None) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if error.code == "not_authenticated":
        headers["WWW-Authenticate"] = "Bearer"
    if error.retry_after_s is not None:
        headers["Retry-After"] = str(error.retry_after_s)
    return JSONResponse(
        {"request_id": request_id, "ok": False, "error": describe(error)},
        status_code=status or _STATUS[error.code],
        headers=headers,
    )
