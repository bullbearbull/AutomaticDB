"""등록, 로그인, 로그아웃."""

from __future__ import annotations

import secrets
import uuid
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from webauthn.helpers import base64url_to_bytes

from automaticdb.access import limits, passkey
from automaticdb.access.change import Label
from automaticdb.access.credential import NewCredential, SignedCredential
from automaticdb.access.job import BeginRegistration, FinishRegistration
from automaticdb.access.passkey import InvalidPasskey, Site
from automaticdb.access.secret import digest, new_secret, setup_code_digest
from automaticdb.say import Say
from automaticdb.web.caller import LoggedIn, Person, too_many
from automaticdb.web.envelope import ApiError, Note, success
from automaticdb.web.jobs import hand_over
from automaticdb.web.services import services

router = APIRouter(prefix="/v1", tags=["로그인"])


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SetupCode(_Strict):
    code: Annotated[str, Field(min_length=1, max_length=100)]
    #: 화면에 보일 이름. 되살리는 코드이면 예전 이름을 그대로 쓴다.
    name: Label | None = None
    #: 등록할 기기의 이름.
    label: Label


class FirstDevice(_Strict):
    credential: NewCredential


class Answer(_Strict):
    credential: SignedCredential


@router.post("/registrations", summary="설정 코드로 등록을 시작한다")
async def begin_registration(request: Request, body: SetupCode) -> JSONResponse:
    # 코드는 서버 PC에서만 쓴다. 다른 곳에서 넘겨받은 요청은 받지 않는다.
    if any(name in request.headers for name in ("forwarded", "x-forwarded-for", "via")):
        raise ApiError(
            "out_of_scope",
            Say(
                "설정 코드는 서버 PC에서만 사용할 수 있습니다.",
                "Setup codes work only on the server itself.",
            ),
            where=None,
            what_to_do=Say(
                f"서버 PC의 브라우저에서 {services(request).site.origin} 을 여세요.",
                f"Open {services(request).site.origin} in a browser on the server.",
            ),
            retry="no",
        )
    job = BeginRegistration(
        code_hash=setup_code_digest(body.code).hex(), name=body.name, label=body.label
    )
    return success(request.state.request_id, await hand_over(services(request).state, job))


@router.post("/registrations/{registration_id}", summary="기기의 답을 보내 등록을 마친다")
async def finish_registration(
    request: Request, registration_id: uuid.UUID, body: FirstDevice
) -> JSONResponse:
    job = FinishRegistration(
        registration_id=registration_id,
        account_id=None,
        credential=body.credential.model_dump(),
    )
    made = await hand_over(services(request).state, job)
    return await _log_in(request, made["account_id"], made["device_id"])


@router.post("/login", summary="로그인을 시작한다")
async def begin_login(request: Request) -> JSONResponse:
    login_id, challenge = uuid.uuid4(), secrets.token_bytes(32)
    async with services(request).state.connection() as conn:
        await conn.execute(
            "INSERT INTO access.login_challenge (login_id, challenge, expires_at)"
            " VALUES (%s, %s, now() + %s)",
            [login_id, challenge, limits.LOGIN_ANSWER],
        )
    # 누구의 기기가 있는지 알리지 않는다. 어느 기기로 들어올지는 브라우저가 고르게 한다.
    options = passkey.assertion_options(services(request).site, challenge, [])
    return success(request.state.request_id, {"login_id": str(login_id), "options": options})


@router.post("/login/{login_id}", summary="기기의 답을 보내 로그인한다")
async def finish_login(request: Request, login_id: uuid.UUID, body: Answer) -> JSONResponse:
    address = request.client.host if request.client else ""
    async with services(request).state.connection() as conn:
        # 맞든 틀리든 한 번만 쓴다.
        cursor = await conn.execute(
            "DELETE FROM access.login_challenge WHERE login_id = %s"
            " RETURNING challenge, expires_at > now()",
            [login_id],
        )
        row = await cursor.fetchone()
        if row is None or not row[1]:
            raise _refused()
        account_id, device_id = await _verify(
            conn, services(request).site, row[0], body.credential.model_dump(), address
        )
    return await _log_in(request, account_id, device_id)


async def _verify(
    conn: psycopg.AsyncConnection,
    site: Site,
    challenge: bytes,
    credential: dict[str, Any],
    address: str,
) -> tuple[int, int]:
    try:
        credential_id = passkey.credential_id(credential)
        handle = base64url_to_bytes(credential["response"]["userHandle"] or "")
    except ValueError as error:
        raise _refused() from error
    except InvalidPasskey as error:
        raise _refused() from error
    cursor = await conn.execute(
        """
        SELECT d.account_id, d.device_id, d.public_key, d.sign_count, a.handle = %s
        FROM access.usable_device d JOIN access.account a USING (account_id)
        WHERE d.credential_id = %s AND d.rp_id = %s AND a.active
        """,
        [handle, credential_id, site.rp_id],
    )
    row = await cursor.fetchone()
    if row is None:
        raise _refused()
    account_id, device_id, public_key, sign_count, same_person = row
    await _check_block(conn, account_id, address)
    try:
        if not same_person:
            raise InvalidPasskey
        counted = passkey.verify_assertion(
            site, challenge, credential, public_key=public_key, sign_count=sign_count
        )
    except InvalidPasskey as error:
        await _count_failure(conn, account_id, address)
        raise _refused() from error
    await conn.execute(
        "UPDATE access.device SET sign_count = %s, last_used_at = now() WHERE device_id = %s",
        [counted, device_id],
    )
    await conn.execute(
        "DELETE FROM access.login_failure WHERE account_id = %s AND address = %s",
        [account_id, address],
    )
    return account_id, device_id


async def _check_block(conn: psycopg.AsyncConnection, account_id: int, address: str) -> None:
    cursor = await conn.execute(
        "SELECT ceil(extract(epoch FROM last_at + %s - now()))::int FROM access.login_failure"
        " WHERE account_id = %s AND address = %s AND failures >= %s AND last_at > now() - %s",
        [limits.LOGIN_BLOCK, account_id, address, limits.LOGIN_FAILURES, limits.LOGIN_BLOCK],
    )
    row = await cursor.fetchone()
    if row is not None:
        raise too_many(
            Say(
                "로그인에 여러 번 실패해 잠시 차단했습니다.",
                "Login is blocked for a while after too many failed attempts.",
            ),
            row[0],
        )


async def _count_failure(conn: psycopg.AsyncConnection, account_id: int, address: str) -> None:
    await conn.execute(
        """
        INSERT INTO access.login_failure AS f (account_id, address, failures) VALUES (%s, %s, 1)
        ON CONFLICT (account_id, address) DO UPDATE SET
            failures = CASE WHEN f.last_at > now() - %s THEN f.failures + 1 ELSE 1 END,
            last_at = now()
        """,
        [account_id, address, limits.LOGIN_BLOCK],
    )


def _refused() -> ApiError:
    # 등록하지 않은 기기인지, 시간이 지났는지, 서명이 틀렸는지 가려 주지 않는다.
    return ApiError(
        "not_authenticated",
        Say("로그인하지 못했습니다.", "Couldn't log in."),
        where=None,
        what_to_do=Say("등록된 패스키로 다시 시도하세요.", "Try again with a registered passkey."),
        retry="after_fix",
    )


async def _log_in(request: Request, account_id: int, device_id: int) -> JSONResponse:
    secret, page_key = new_secret(), new_secret()
    async with services(request).state.connection() as conn:
        await conn.execute(
            "INSERT INTO access.session (session_hash, page_hash, account_id, device_id)"
            " VALUES (%s, %s, %s, %s)",
            [digest(secret), digest(page_key), account_id, device_id],
        )
    answer = success(request.state.request_id, {"page_key": page_key})
    answer.set_cookie(
        services(request).cookie,
        secret,
        max_age=int(limits.SESSION_LONGEST.total_seconds()),
        httponly=True,
        samesite="strict",
        # localhost는 https가 아니다. Safari는 그런 곳에서 Secure 쿠키를 저장하지 않는다.
        secure=False,
    )
    return answer


@router.get("/session", summary="지금 로그인한 사람")
async def read_session(request: Request, person: LoggedIn) -> JSONResponse:
    async with services(request).state.connection() as conn:
        cursor = await conn.execute(
            "SELECT (SELECT count(*) FROM access.usable_device WHERE account_id = %s),"
            " devices_for_change FROM access.login_policy",
            [person.account_id],
        )
        row = await cursor.fetchone()
    notes = []
    if row is not None and row[0] < row[1]:
        notes.append(
            Note(
                "more_devices_needed",
                Say(
                    f"사용할 수 있는 패스키가 {row[0]}개입니다. 토큰을 발급하거나 설정을 바꾸려면 "
                    f"{row[1]}개 이상 필요합니다.",
                    f"Passkeys you can use: {row[0]}. Issuing tokens and changing settings takes "
                    f"{row[1]} or more.",
                ),
            )
        )
    elif row is not None and row[0] == 1:
        notes.append(
            Note(
                "one_device",
                Say(
                    "사용할 수 있는 패스키가 하나뿐입니다. 잃어버리면 서버 PC에서 복구해야 "
                    "로그인할 수 있습니다.",
                    "You have only one usable passkey. If you lose it, you have to recover on "
                    "the server before you can log in.",
                ),
            )
        )
    return success(request.state.request_id, _describe(person), notes)


def _describe(person: Person) -> dict[str, Any]:
    return {
        "name": person.name,
        "role": person.role,
        "device_id": person.device_id,
    }


@router.post("/logout", summary="로그아웃한다")
async def log_out(request: Request, person: LoggedIn) -> JSONResponse:
    async with services(request).state.connection() as conn:
        await conn.execute(
            "DELETE FROM access.session WHERE session_hash = %s", [person.session_hash]
        )
    answer = success(request.state.request_id, {})
    answer.delete_cookie(services(request).cookie, httponly=True, samesite="strict")
    return answer
