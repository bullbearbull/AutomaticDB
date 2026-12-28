"""기기, 토큰, 설정. 바꾸는 일은 등록한 기기로 다시 확인하고 나서 한다."""

from __future__ import annotations

import json
import uuid
from base64 import b64decode
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from automaticdb.access import limits
from automaticdb.access.change import Change
from automaticdb.access.credential import NewCredential, SignedCredential
from automaticdb.access.job import ConfirmChange, FinishRegistration, ProposeChange
from automaticdb.access.permission import SETTINGS_MANAGE
from automaticdb.access.secret import digest, new_token
from automaticdb.loading.sealing import new_private_key, open_answer, public_part
from automaticdb.web.caller import LoggedIn
from automaticdb.web.envelope import success
from automaticdb.web.helper import Status
from automaticdb.web.jobs import hand_over
from automaticdb.web.services import services

router = APIRouter(prefix="/v1/admin", tags=["관리"])


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Proposal(_Strict):
    change: Change


class Answer(_Strict):
    credential: SignedCredential


class AddedDevice(_Strict):
    # JSON에서는 글자로 온다.
    registration_id: Annotated[uuid.UUID, Field(strict=False)]
    credential: NewCredential


async def _rows(request: Request, statement: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    async with (
        services(request).state.connection() as conn,
        conn.cursor(row_factory=dict_row) as cursor,
    ):
        await cursor.execute(statement.encode(), values)
        return [_plain(row) for row in await cursor.fetchall()]


def _plain(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}


@router.get("/devices", summary="내가 등록한 기기")
async def list_devices(request: Request, person: LoggedIn) -> JSONResponse:
    rows = await _rows(
        request,
        """
        SELECT d.device_id, d.label, d.synced, d.created_at, d.last_used_at,
               d.device_id = %(current)s AS is_current,
               u.device_id IS NOT NULL AS usable, u.usable_until
        FROM access.device d LEFT JOIN access.usable_device u USING (device_id)
        WHERE d.account_id = %(account)s ORDER BY d.device_id
        """,
        {"account": person.account_id, "current": person.device_id},
    )
    policy = await _rows(request, "SELECT devices_for_change FROM access.login_policy", {})
    return success(request.state.request_id, {"devices": rows, **policy[0]})


@router.post("/devices", summary="기기의 답을 보내 기기를 더 등록한다")
async def add_device(request: Request, person: LoggedIn, body: AddedDevice) -> JSONResponse:
    job = FinishRegistration(
        registration_id=body.registration_id,
        account_id=person.account_id,
        credential=body.credential.model_dump(),
    )
    made = await hand_over(services(request).state, job)
    return success(
        request.state.request_id, {"device_id": made["device_id"], "synced": made["synced"]}
    )


@router.get("/tokens", summary="내가 발급한 토큰")
async def list_tokens(request: Request, person: LoggedIn) -> JSONResponse:
    rows = await _rows(
        request,
        """
        SELECT t.token_id, t.label, t.abilities, t.all_tables,
               ARRAY(SELECT e.name FROM access.api_token_table s
                     JOIN catalog.table_entry e USING (table_id)
                     WHERE s.token_id = t.token_id
                     UNION ALL SELECT g.name FROM access.api_token_target g
                     WHERE g.token_id = t.token_id ORDER BY 1) AS tables,
               t.max_rows, t.calls_per_minute, t.calls_per_day,
               t.created_at, t.expires_at, u.last_used_at,
               CASE WHEN t.stopped_at IS NOT NULL THEN 'stopped'
                    WHEN t.expires_at <= now() THEN 'expired'
                    WHEN t.abilities = ARRAY['data:read']
                     AND coalesce(u.last_used_at, t.created_at) <= now() - %(idle)s THEN 'idle'
                    ELSE 'active' END AS status
        FROM access.api_token t LEFT JOIN access.token_use u USING (token_id)
        WHERE t.account_id = %(account)s ORDER BY t.token_id DESC
        """,
        {"account": person.account_id, "idle": limits.TOKEN_IDLE},
    )
    return success(request.state.request_id, {"tokens": rows})


async def _stop(conn: psycopg.AsyncConnection, person: LoggedIn, token_id: int | None) -> int:
    cursor = await conn.execute(
        """
        SELECT access.stop_tokens(
            ARRAY(SELECT token_id FROM access.api_token
                  WHERE account_id = %s AND (%s::bigint IS NULL OR token_id = %s)), %s)
        """,
        [person.account_id, token_id, token_id, person.account_id],
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


# 새는 토큰을 서둘러 막을 수 있도록, 멈추는 일에는 기기 확인을 묻지 않는다.
@router.post("/tokens/stop-all", summary="내 토큰을 모두 멈춘다")
async def stop_all_tokens(request: Request, person: LoggedIn) -> JSONResponse:
    async with services(request).state.connection() as conn:
        return success(request.state.request_id, {"stopped": await _stop(conn, person, None)})


@router.post("/tokens/{token_id}/stop", summary="내 토큰 하나를 멈춘다")
async def stop_token(
    request: Request, person: LoggedIn, token_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
) -> JSONResponse:
    async with services(request).state.connection() as conn:
        return success(request.state.request_id, {"stopped": await _stop(conn, person, token_id)})


@router.get("/settings", summary="로그인의 설정")
async def read_settings(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    rows = await _rows(
        request,
        """
        SELECT synced_devices, changed_at, devices_for_change,
               -- 내가 계속 쓸 수 있는 기기. 이보다 큰 수로는 올릴 수 없다.
               (SELECT count(*) FROM access.usable_device
                WHERE account_id = %(account)s AND usable_until IS NULL) AS lasting_devices,
               (SELECT count(*) FROM access.usable_device
                WHERE account_id = %(account)s) AS usable_devices
        FROM access.login_policy
        """,
        {"account": person.account_id},
    )
    policy = rows[0]
    mine = {name: policy.pop(name) for name in ("usable_devices", "lasting_devices")}
    return success(request.state.request_id, {"login_policy": policy, **mine})


@router.post("/confirmations", summary="바꿀 것을 적고, 기기로 확인할 것을 받는다")
async def propose(request: Request, person: LoggedIn, body: Proposal) -> JSONResponse:
    job = ProposeChange(account_id=person.account_id, change=body.change)
    return success(request.state.request_id, await hand_over(services(request).state, job))


@router.post("/confirmations/{confirmation_id}", summary="기기의 답을 보내 적은 대로 바꾼다")
async def confirm(
    request: Request, person: LoggedIn, confirmation_id: uuid.UUID, body: Answer
) -> JSONResponse:
    # 토큰은 여기서 만들어 바로 돌려준다. 집행과 DB에는 해시만 넘긴다.
    token = new_token()
    # 연 번호는 이 요청만 여는 열쇠로 잠가서 받는다. DB에는 잠근 채로만 지나간다.
    answer_key = new_private_key()
    job = ConfirmChange(
        account_id=person.account_id,
        confirmation_id=confirmation_id,
        credential=body.credential.model_dump(),
        token_hash=digest(token).hex(),
        answer_key=public_part(answer_key).hex(),
    )
    done = await hand_over(services(request).state, job)
    if done["action"] == "token.issue":
        done["token"] = token
    elif done["action"] == "number.reveal":
        done["values"] = json.loads(open_answer(b64decode(done.pop("sealed")), answer_key))
    return success(request.state.request_id, done)


class UseAi(_Strict):
    #: 참이면 모델을 내려받아 쓰고, 거짓이면 지운다.
    use: bool


def _told(status: Status) -> dict[str, Any]:
    return status.model_dump(exclude_unset=True)


@router.get("/ai", summary="이름을 지어 주는 이 컴퓨터의 AI")
async def read_ai(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    return success(request.state.request_id, _told(await services(request).helper.status()))


# 데이터를 보는 범위도 보호도 달라지지 않으므로 기기 확인을 묻지 않는다.
@router.post("/ai", summary="AI의 모델을 내려받거나 지운다")
async def change_ai(request: Request, person: LoggedIn, body: UseAi) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    status = await services(request).helper.change("use" if body.use else "drop")
    # 모델을 새로 받으면 될 수 있다.
    await services(request).namer.start_over()
    return success(request.state.request_id, _told(status))
