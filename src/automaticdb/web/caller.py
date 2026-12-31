"""부른 쪽이 누구인지, 무엇을 할 수 있는지 가린다."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any

import psycopg
from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from automaticdb.access import limits
from automaticdb.access.permission import ROLES
from automaticdb.access.secret import digest
from automaticdb.loading.sealing import part_key
from automaticdb.say import Say
from automaticdb.web.catalog import TABLE_NAME
from automaticdb.web.envelope import ApiError
from automaticdb.web.services import services

#: 화면만 아는 값을 싣는 헤더.
#:
#: 쿠키는 포트를 가리지 않으므로, 이 주소의 화면만 갖는 값이 함께 와야 로그인으로 본다.
PAGE_HEADER = "X-AutomaticDB-Page"
#: 화면이 사람 없이 스스로 묻는 것. 이것만으로는 쓰고 있는 것으로 보지 않는다.
WATCH_HEADER = "X-AutomaticDB-Watch"


@dataclass(frozen=True)
class Person:
    """로그인한 사람."""

    account_id: int
    name: str
    role: str
    device_id: int
    session_hash: bytes

    def require(self, permission: str) -> None:
        if permission not in ROLES[self.role]:
            raise out_of_scope(
                Say("이 작업을 할 권한이 없습니다.", "You don't have permission to do this."),
                Say("관리자에게 권한을 요청하세요.", "Ask an admin for access."),
            )


@dataclass(frozen=True)
class Token:
    """프로그램이 쓰는 토큰."""

    token_id: int
    #: 발급한 사람.
    account_id: int
    abilities: frozenset[str]
    all_tables: bool
    #: 기한이 얼마 남지 않았으면 그 날. 넣는 토큰의 답에 알린다.
    ends_soon: date | None
    #: 나누어 보낸 덩어리를 잠그는 열쇠.
    part_key: bytes = field(repr=False)

    def require(self, permission: str) -> None:
        if permission not in self.abilities:
            raise out_of_scope(
                Say("이 토큰으로는 할 수 없는 작업입니다.", "This token can't do that."),
                Say(
                    "토큰을 발급한 사람에게 권한을 확인하세요.",
                    "Check the token's access with the person who issued it.",
                ),
            )


def out_of_scope(message: Say, what_to_do: Say, where: str | None = None) -> ApiError:
    return ApiError("out_of_scope", message, where=where, what_to_do=what_to_do, retry="no")


def _unknown() -> ApiError:
    # 무엇이 틀렸는지는 알리지 않는다.
    return ApiError(
        "not_authenticated",
        Say("로그인하거나 유효한 토큰을 보내야 합니다.", "Log in or send a valid token."),
        where=None,
        what_to_do=Say(
            "화면에서 로그인하거나, Authorization: Bearer 헤더에 토큰을 넣으세요. 토큰이 "
            "중지되었거나 만료되었다면 화면에서 새로 발급하세요.",
            "Log in on the screen, or put a token in the Authorization: Bearer header. If the "
            "token was stopped or has expired, issue a new one on the screen.",
        ),
        retry="after_fix",
    )


_bearer = HTTPBearer(auto_error=False, description="화면에서 발급한 토큰")


async def identify(
    request: Request,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)],
) -> Person | Token:
    """토큰을 실었으면 토큰으로만 본다. 쿠키가 함께 와도 권한을 합치지 않는다."""
    if "authorization" in request.headers:
        if bearer is None:
            raise _unknown()
        async with services(request).state.connection() as conn:
            return await _read_token(conn, bearer.credentials)
    secret = request.cookies.get(services(request).cookie)
    page_key = request.headers.get(PAGE_HEADER)
    if not secret or not page_key:
        raise _unknown()
    async with services(request).state.connection() as conn:
        return await _read_session(
            conn, digest(secret), digest(page_key), is_watching=WATCH_HEADER in request.headers
        )


async def identify_person(caller: Annotated[Person | Token, Depends(identify)]) -> Person:
    if isinstance(caller, Token):
        raise out_of_scope(
            Say("토큰으로는 호출할 수 없습니다.", "This can't be called with a token."),
            Say("화면에서 로그인한 뒤 사용하세요.", "Log in on the screen to do this."),
        )
    return caller


AnyCaller = Annotated[Person | Token, Depends(identify)]
LoggedIn = Annotated[Person, Depends(identify_person)]


async def _read_session(
    conn: psycopg.AsyncConnection, session: bytes, page: bytes, *, is_watching: bool
) -> Person:
    cursor = await conn.execute(
        """
        SELECT a.account_id, a.name, a.role, s.device_id,
               s.last_used_at < now() - interval '1 minute'
        FROM access.session s
        JOIN access.account a USING (account_id)
        JOIN access.usable_device d USING (device_id)
        WHERE s.session_hash = %s AND s.page_hash = %s AND a.active
          AND s.last_used_at > now() - %s AND s.created_at > now() - %s
        """,
        [session, page, limits.SESSION_IDLE, limits.SESSION_LONGEST],
    )
    row = await cursor.fetchone()
    if row is None:
        raise _unknown()
    account_id, name, role, device_id, stale = row
    if stale and not is_watching:
        await conn.execute(
            "UPDATE access.session SET last_used_at = now() WHERE session_hash = %s", [session]
        )
    return Person(account_id, name, role, device_id, session)


async def _read_token(conn: psycopg.AsyncConnection, text: str) -> Token:
    cursor = await conn.execute(
        """
        SELECT t.token_id, t.account_id, t.abilities, t.all_tables,
               t.calls_per_minute, t.calls_per_day, a.role,
               CASE WHEN t.expires_at < now() + %(soon)s THEN t.expires_at::date END
        FROM access.api_token t
        JOIN access.account a USING (account_id)
        LEFT JOIN access.token_use u USING (token_id)
        WHERE t.token_hash = %(hash)s AND t.stopped_at IS NULL AND t.expires_at > now()
          AND a.active
          -- 넣는 일은 몇 달에 한 번일 수 있어, 오래 쓰지 않았다고 막지 않는다. 기한은 그대로다.
          AND (t.abilities = ARRAY['data:load']
               OR coalesce(u.last_used_at, t.created_at) > now() - %(idle)s)
        """,
        {"hash": digest(text), "idle": limits.TOKEN_IDLE, "soon": limits.TOKEN_ENDS_SOON},
    )
    row = await cursor.fetchone()
    if row is None:
        raise _unknown()
    token_id, account_id, abilities, all_tables, per_minute, per_day, role, ends_soon = row
    await _count(conn, token_id, per_minute, per_day)
    # 토큰은 발급한 사람보다 많은 일을 할 수 없다. 그 사람의 권한이 줄면 토큰도 준다.
    allowed = ROLES[role] & set(abilities)
    return Token(token_id, account_id, frozenset(allowed), all_tables, ends_soon, part_key(text))


async def _count(
    conn: psycopg.AsyncConnection, token_id: int, per_minute: int, per_day: int
) -> None:
    cursor = await conn.execute(
        """
        INSERT INTO access.token_use AS u
            (token_id, last_used_at, minute, minute_calls, day, day_calls)
        VALUES (%s, now(), date_trunc('minute', now()), 1, current_date, 1)
        ON CONFLICT (token_id) DO UPDATE SET
            last_used_at = now(),
            minute_calls = CASE WHEN u.minute = excluded.minute THEN u.minute_calls + 1 ELSE 1 END,
            minute = excluded.minute,
            day_calls = CASE WHEN u.day = excluded.day THEN u.day_calls + 1 ELSE 1 END,
            day = excluded.day
        RETURNING minute_calls, day_calls,
            ceil(extract(epoch FROM minute + interval '1 minute' - now()))::int,
            ceil(extract(epoch FROM (day + 1)::timestamptz - now()))::int
        """,
        [token_id],
    )
    row: Any = await cursor.fetchone()
    this_minute, today, next_minute_s, tomorrow_s = row
    if today > per_day:
        raise too_many(
            Say("하루 호출 한도를 넘었습니다.", "The daily call limit was reached."), tomorrow_s
        )
    if this_minute > per_minute:
        raise too_many(
            Say("1분 호출 한도를 넘었습니다.", "The per-minute call limit was reached."),
            next_minute_s,
        )


def too_many(message: Say, wait_s: int) -> ApiError:
    return ApiError(
        "too_many_requests",
        message,
        where=None,
        what_to_do=Say(f"{wait_s}초 뒤에 다시 시도하세요.", f"Try again in {wait_s} seconds."),
        retry="later",
        retry_after_s=wait_s,
    )


async def check_table(conn: psycopg.AsyncConnection, token: Token, name: str, where: str) -> None:
    """이 토큰의 범위에 든 표인가. 없는 표와 범위 밖의 표를 가려 주지 않는다."""
    if token.all_tables:
        return
    cursor = await conn.execute(
        """
        SELECT 1 FROM access.api_token_table s JOIN catalog.table_entry t USING (table_id)
        WHERE s.token_id = %s AND t.name = %s
        """,
        # 표의 이름이 될 수 없는 것은 없는 표로 본다.
        [token.token_id, name if TABLE_NAME.fullmatch(name) else None],
    )
    if await cursor.fetchone() is None:
        raise out_of_scope(
            Say("이 토큰으로 볼 수 없는 표입니다.", "This token can't read this table."),
            Say(
                "토큰을 발급한 사람에게 권한을 확인하세요.",
                "Check the token's access with the person who issued it.",
            ),
            where,
        )
