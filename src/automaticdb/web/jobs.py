"""사람, 기기, 토큰을 바꾸는 일을 집행에 맡기고 답을 기다린다."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import timedelta
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from automaticdb.access import limits
from automaticdb.access.job import CHANNEL, Job, Reason
from automaticdb.web.envelope import ApiError, Retry

_LOOK_EVERY_S = 0.03


async def hand_over(
    state: AsyncConnectionPool, job: Job, wait: timedelta = limits.JOB_WAIT
) -> dict[str, Any]:
    job_id = uuid.uuid4()
    async with state.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO access.job (job_id, kind, body) VALUES (%s, %s, %s)",
            [job_id, job.kind, Jsonb(job.model_dump(mode="json", exclude={"kind"}))],
        )
        await conn.execute("SELECT pg_notify(%s, '')", [CHANNEL])
    deadline = time.monotonic() + wait.total_seconds()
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
        message = message.replace("{needed}", str(result.get("needed")))
        raise ApiError(code, message, where=result.get("where"), what_to_do=what_to_do, retry=retry)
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
    "more_devices_needed": (
        "conflict",
        "쓸 수 있는 기기가 {needed}개 이상일 때 할 수 있습니다.",
        "기기를 더 등록하세요. 필요한 수를 낮추려면 서버 PC에서 `automaticdb change-devices` 뒤에"
        " 낮출 수를 적어 실행하세요.",
        "after_fix",
    ),
    "fixed_devices_needed": (
        "conflict",
        "동기화되지 않는 기기(보안 키 등)를 먼저 {needed}개 이상 등록해야 합니다.",
        "그런 기기를 등록한 뒤에 다시 하세요. 막고 14일이 지나면 그런 기기로만 들어올 수 있습니다.",
        "after_fix",
    ),
    "lasting_devices_needed": (
        "conflict",
        "계속 쓸 수 있는 기기가 {needed}개 이상일 때 그 수로 정할 수 있습니다.",
        "기기를 먼저 더 등록하세요. 막아 두어 곧 못 쓰게 될 동기화되는 패스키는 세지 않습니다.",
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
    "no_such_column": (
        "column_not_available",
        "그 일을 할 수 있는 컬럼이 아닙니다.",
        "GET /v1/tables/{name} 으로 컬럼을 확인하세요.",
        "after_fix",
    ),
    "table_exists": (
        "conflict",
        "같은 이름의 표가 이미 있습니다. 숨긴 표일 수도 있습니다.",
        "다른 이름을 쓰세요.",
        "after_fix",
    ),
    "column_exists": (
        "conflict",
        "같은 이름의 컬럼이 이미 있습니다. 숨긴 컬럼일 수도 있습니다.",
        "다른 이름을 쓰세요.",
        "after_fix",
    ),
    "table_busy": (
        "unavailable",
        "다른 일이 이 표를 쓰고 있습니다.",
        "잠시 뒤에 다시 하세요.",
        "later",
    ),
    "subject_needed": (
        "conflict",
        "개인정보가 있는 표입니다. 누구의 정보인지 먼저 답해야 합니다.",
        "표의 '누구의 정보인가'에 답한 뒤에 다시 하세요.",
        "after_fix",
    ),
    "subject_not_usable": (
        "conflict",
        "그 답은 쓸 수 없습니다.",
        "가리는 컬럼은 고를 수 없고, 개인정보가 있는 표에는 '사람의 정보가 없다'고 할 수 없습니다.",
        "after_fix",
    ),
    "no_such_number_system": (
        "invalid_request",
        "그런 번호 체계가 없습니다.",
        "GET /v1/number-systems 로 확인하세요.",
        "after_fix",
    ),
    "values_do_not_fit": (
        "conflict",
        "바꾸면 달라지거나 들어가지 않는 값이 있습니다.",
        "앞자리 0이나 숫자가 아닌 글자가 있는지 확인하세요. 그런 값이 있으면 글자로 둡니다.",
        "after_fix",
    ),
    "history_does_not_fit": (
        "conflict",
        "지금 값은 들어가지만, 앞의 적재를 되돌릴 때 쓰는 값이 들어가지 않습니다.",
        "글자로 두거나, 그 타입의 컬럼을 새로 더해 값을 다시 넣으세요.",
        "after_fix",
    ),
    "type_not_changeable": (
        "invalid_request",
        "바로 바꿀 수 없는 타입입니다.",
        "글자로 먼저 바꾼 뒤에 다시 하세요.",
        "after_fix",
    ),
    "column_in_use": (
        "conflict",
        "다른 데에 쓰고 있어 바꿀 수 없는 컬럼입니다.",
        "줄을 구분하는 키, 누구의 정보인지 알려 주는 컬럼, 다른 표와 이은 컬럼, 프로그램 자료의"
        " 묶음을 가르는 컬럼인지 확인하세요. 번호를 가리려면 타입이 글자여야 합니다.",
        "after_fix",
    ),
    "column_has_values": (
        "conflict",
        "이미 값이 든 컬럼은 이렇게 바꿀 수 없습니다.",
        "그 값을 넣은 적재를 되돌리고 바꾼 뒤에 다시 넣으세요.",
        "after_fix",
    ),
    "relation_not_usable": (
        "conflict",
        "그 표와는 이을 수 없습니다.",
        "키가 하나이고 타입이 같은 표를 고르세요. 프로그램이 묶음마다 바꾸는 표는 고를 수"
        " 없습니다.",
        "after_fix",
    ),
    "hidden_too_recently": (
        "conflict",
        "숨긴 지 30일이 지나야 지울 수 있습니다.",
        "급하지 않으면 그때까지 두세요. 그 사이에는 바로 되살릴 수 있습니다.",
        "later",
    ),
    "number_key_missing": (
        "conflict",
        "번호를 여는 열쇠가 이 PC에 없습니다.",
        "서버 PC에서 `automaticdb number-key --restore`로 적어 둔 열쇠를 되살리세요.",
        "after_fix",
    ),
    "no_such_row": (
        "conflict",
        "고른 행이 없습니다.",
        "표를 다시 조회하고 고르세요.",
        "after_fix",
    ),
    "no_such_feed": (
        "not_found",
        "그런 자료가 없습니다.",
        "프로그램 자료의 목록을 다시 여세요.",
        "after_fix",
    ),
    "table_not_loadable": (
        "conflict",
        "자료를 넣을 수 없는 표입니다.",
        "올린 파일이나 프로그램 자료로 만든 표를 고르세요.",
        "after_fix",
    ),
    "columns_needed": (
        "conflict",
        "비면 안 되는 컬럼에 넣을 것이 없습니다.",
        "키와 비면 안 되는 컬럼마다 보내는 컬럼을 고르세요.",
        "after_fix",
    ),
    "keys_needed": (
        "conflict",
        "줄을 구분하는 키가 없는 표에는 덮어쓸 수 없습니다.",
        "더하기를 고르거나, 새 표로 만들면서 키를 고르세요.",
        "after_fix",
    ),
    "groups_not_usable": (
        "conflict",
        "이 표에서는 묶음마다 바꿀 수 없습니다.",
        "줄을 구분하는 키가 없고, 다른 표가 가리키지 않는 표를 고르세요. 묶음을 가르는 컬럼은"
        " 글자이고, 번호를 가리지 않는 컬럼이어야 합니다.",
        "after_fix",
    ),
    "replace_not_sent": (
        "conflict",
        "보내는 프로그램이 통째로 바꾸라고 한 자료가 아닙니다.",
        "바뀐 행만 보내는 자료이면 나머지 행이 지워집니다. 더하기나 덮어쓰기를 고르세요.",
        "after_fix",
    ),
    "feed_changed": (
        "conflict",
        "그 사이에 이 자료를 다시 정했습니다.",
        "목록을 다시 열고, 지금 정해져 있는 것을 본 뒤에 하세요.",
        "after_fix",
    ),
    "number_answered": (
        "conflict",
        "이 컬럼의 번호를 어떻게 할지 이미 다르게 정했습니다.",
        "한 표에 함께 넣는 자료이면 같은 답을 고르세요. 앞에 정한 답은 '표'에서 바꿉니다.",
        "after_fix",
    ),
    "table_taken": (
        "conflict",
        "묶음마다 바꾸는 표에는 자료를 하나만 넣을 수 있습니다.",
        "다른 표를 고르거나 새 표로 만드세요. 다른 자료가 넣은 행이 있으면 그 행까지 지울 수"
        " 있습니다.",
        "after_fix",
    ),
}
