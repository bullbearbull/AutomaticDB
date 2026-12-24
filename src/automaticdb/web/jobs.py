"""사람, 기기, 토큰을 바꾸는 일을 집행에 맡기고 답을 기다린다."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from automaticdb.access import limits
from automaticdb.access.job import CHANNEL, Job, Reason
from automaticdb.web.envelope import ApiError, Retry

_LOOK_EVERY_S = 0.03


async def hand_over(state: AsyncConnectionPool, job: Job) -> dict[str, Any]:
    job_id = uuid.uuid4()
    async with state.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO access.job (job_id, kind, body) VALUES (%s, %s, %s)",
            [job_id, job.kind, Jsonb(job.model_dump(mode="json", exclude={"kind"}))],
        )
        await conn.execute("SELECT pg_notify(%s, '')", [CHANNEL])
    deadline = time.monotonic() + limits.JOB_WAIT.total_seconds()
    while time.monotonic() < deadline:
        await asyncio.sleep(_LOOK_EVERY_S)
        async with state.connection() as conn:
            cursor = await conn.execute(
                "SELECT result FROM access.job WHERE job_id = %s AND finished_at IS NOT NULL",
                [job_id],
            )
            row = await cursor.fetchone()
        if row is not None:
            return _read(row[0])
    raise ApiError(
        "unavailable",
        "바꾸는 일을 맡은 프로세스가 답하지 않습니다.",
        where=None,
        what_to_do="잠시 뒤에 다시 하세요. 되풀이되면 켜 둔 화면의 기록을 확인하세요.",
        retry="later",
    )


def _read(result: dict[str, Any]) -> dict[str, Any]:
    reason = result.get("refused")
    if reason is not None:
        code, message, what_to_do, retry = REASONS[reason]
        raise ApiError(code, message, where=None, what_to_do=what_to_do, retry=retry)
    if result.get("failed"):
        raise ApiError(
            "internal_error",
            "처리하지 못했습니다.",
            where=None,
            what_to_do="켜 둔 화면의 기록을 확인하세요.",
            retry="no",
        )
    return result


#: 집행이 거절한 까닭마다 오류의 이름, 알릴 말, 할 일, 다시 불러도 되는가.
REASONS: dict[Reason, tuple[str, str, str, Retry]] = {
    "not_readable": (
        "invalid_request",
        "요청의 모양이 맞지 않습니다.",
        "GET /v1/openapi.json 에서 요청의 모양을 확인하세요.",
        "after_fix",
    ),
    "code_not_valid": (
        "not_authenticated",
        "쓸 수 없는 설정 코드입니다.",
        "서버 PC에서 `automaticdb setup-code`로 코드를 새로 내세요.",
        "after_fix",
    ),
    "name_needed": (
        "invalid_request",
        "이름을 적어야 합니다.",
        "name에 화면에 보일 이름을 적으세요.",
        "after_fix",
    ),
    "expired": (
        "conflict",
        "시간이 지났거나 이미 쓴 확인입니다.",
        "처음부터 다시 하세요.",
        "after_fix",
    ),
    "device_not_verified": (
        "not_confirmed",
        "기기를 확인하지 못했습니다.",
        "PIN, 지문, 얼굴로 확인하는 기기로 처음부터 다시 하세요.",
        "after_fix",
    ),
    "not_allowed": (
        "out_of_scope",
        "이 일을 할 권한이 없습니다.",
        "관리자에게 권한을 부탁하세요.",
        "no",
    ),
    "second_device_needed": (
        "conflict",
        "기기를 둘 이상 등록한 뒤에 할 수 있습니다.",
        "하나를 잃어버려도 들어올 수 있도록 기기를 하나 더 등록하세요.",
        "after_fix",
    ),
    "fixed_devices_needed": (
        "conflict",
        "동기화되지 않는 기기(보안 키 등)를 먼저 둘 이상 등록해야 합니다.",
        "그런 기기를 등록한 뒤에 다시 하세요. 막고 14일이 지나면 그런 기기로만 들어올 수 있습니다.",
        "after_fix",
    ),
    "synced_device": (
        "conflict",
        "여러 기기로 동기화되는 패스키는 받지 않도록 정해져 있습니다.",
        "보안 키처럼 동기화되지 않는 기기로 등록하세요.",
        "after_fix",
    ),
    "synced_device_in_recovery": (
        "conflict",
        "여러 기기로 동기화되는 패스키는 받지 않도록 정해져 있습니다.",
        "보안 키처럼 동기화되지 않는 기기로 등록하세요. 그런 기기가 없으면 서버 PC에서 "
        "`automaticdb setup-code --recover --allow-synced`로 코드를 새로 내세요.",
        "after_fix",
    ),
    "too_many_devices": (
        "conflict",
        "등록할 수 있는 기기의 수를 넘었습니다.",
        "쓰지 않는 기기를 지우세요.",
        "after_fix",
    ),
    "already_registered": (
        "conflict",
        "이미 등록한 기기입니다.",
        "다른 기기로 등록하세요.",
        "after_fix",
    ),
    "no_such_device": (
        "conflict",
        "그런 기기가 없습니다.",
        "기기 목록을 다시 여세요.",
        "after_fix",
    ),
    "last_device": (
        "conflict",
        "지우면 로그인할 기기가 남지 않습니다.",
        "다른 기기를 먼저 등록하세요.",
        "after_fix",
    ),
    "no_such_table": (
        "invalid_request",
        "없는 표를 골랐습니다.",
        "GET /v1/tables 로 표의 이름을 확인하세요.",
        "after_fix",
    ),
}
