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
from automaticdb.say import Say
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
        Say(
            "변경을 처리하는 프로세스가 응답하지 않습니다.",
            "The process that makes changes isn't responding.",
        ),
        where=None,
        what_to_do=Say(
            "잠시 뒤에 다시 시도하세요. 계속되면 AutomaticDB를 실행한 터미널의 기록을 확인하세요.",
            "Try again shortly. If it keeps happening, check the log in the terminal where "
            "AutomaticDB is running.",
        ),
        retry="later",
    )


def _read(result: dict[str, Any]) -> dict[str, Any]:
    reason = result.get("refused")
    if reason is not None:
        code, message, what_to_do, retry = REASONS[reason]
        message = Say(*(text.replace("{needed}", str(result.get("needed"))) for text in message))
        raise ApiError(code, message, where=result.get("where"), what_to_do=what_to_do, retry=retry)
    if result.get("failed"):
        raise ApiError(
            "internal_error",
            Say("처리하지 못했습니다.", "Something went wrong on the server."),
            where=None,
            what_to_do=Say(
                "AutomaticDB를 실행한 터미널의 기록을 확인하세요.",
                "Check the log in the terminal where AutomaticDB is running.",
            ),
            retry="no",
        )
    return result


#: 집행이 거절한 까닭마다 오류의 이름, 알릴 말, 할 일, 다시 불러도 되는가.
REASONS: dict[Reason, tuple[str, Say, Say, Retry]] = {
    "not_readable": (
        "invalid_request",
        Say("요청 형식이 올바르지 않습니다.", "The request isn't in the right format."),
        Say(
            "입력한 내용을 확인하세요. 요청 형식은 GET /v1/openapi.json에 있습니다.",
            "Check what you entered. The request format is at GET /v1/openapi.json.",
        ),
        "after_fix",
    ),
    "code_not_valid": (
        "not_authenticated",
        Say("사용할 수 없는 설정 코드입니다.", "This setup code doesn't work."),
        Say(
            "서버 PC에서 `automaticdb setup-code`를 실행해 새 코드를 받으세요.",
            "Run `automaticdb setup-code` on the server to get a new one.",
        ),
        "after_fix",
    ),
    "name_needed": (
        "invalid_request",
        Say("이름이 필요합니다.", "A name is required."),
        Say("화면에 표시할 이름을 입력하세요.", "Enter the name to show on the screen."),
        "after_fix",
    ),
    "expired": (
        "conflict",
        Say(
            "시간이 지났거나 이미 사용한 확인입니다.",
            "This confirmation has expired or was already used.",
        ),
        Say("처음부터 다시 시도하세요.", "Start again."),
        "after_fix",
    ),
    "device_not_verified": (
        "not_confirmed",
        Say("패스키를 확인하지 못했습니다.", "The passkey couldn't be verified."),
        Say(
            "PIN, 지문, 얼굴 인식을 사용하는 패스키로 다시 시도하세요.",
            "Try again with a passkey that uses a PIN, fingerprint, or face.",
        ),
        "after_fix",
    ),
    "not_allowed": (
        "out_of_scope",
        Say("이 작업을 할 권한이 없습니다.", "You don't have permission to do this."),
        Say("관리자에게 권한을 요청하세요.", "Ask an admin for access."),
        "no",
    ),
    "more_devices_needed": (
        "conflict",
        Say(
            "사용할 수 있는 패스키가 {needed}개 이상 필요합니다.",
            "You need {needed} or more usable passkeys to do this.",
        ),
        Say(
            "패스키를 추가하세요. 필요한 개수를 낮추려면 서버 PC에서 `automaticdb change-devices` "
            "뒤에 숫자를 붙여 실행하세요.",
            "Add a passkey. To lower the number, run `automaticdb change-devices` followed by the "
            "new number on the server.",
        ),
        "after_fix",
    ),
    "fixed_devices_needed": (
        "conflict",
        Say(
            "보안 키처럼 동기화되지 않는 패스키를 먼저 {needed}개 이상 등록해야 합니다.",
            "First you need {needed} or more passkeys that don't sync, such as security keys.",
        ),
        Say(
            "등록한 뒤 다시 시도하세요. 차단하고 14일이 지나면 동기화되지 않는 패스키로만 "
            "로그인할 수 있습니다.",
            "Register them and try again. 14 days after you block synced passkeys, only passkeys "
            "that don't sync can log in.",
        ),
        "after_fix",
    ),
    "lasting_devices_needed": (
        "conflict",
        Say(
            "계속 사용할 수 있는 패스키가 {needed}개 이상 있어야 이 개수로 정할 수 있습니다.",
            "To require this many, you need {needed} or more passkeys that will keep working.",
        ),
        Say(
            "패스키를 먼저 추가하세요. 차단되어 곧 사용할 수 없게 되는 동기화 패스키는 세지 "
            "않습니다.",
            "Add passkeys first. Synced passkeys that are blocked and about to stop working "
            "don't count.",
        ),
        "after_fix",
    ),
    "synced_device": (
        "conflict",
        Say(
            "동기화되는 패스키는 등록할 수 없도록 설정되어 있습니다.",
            "Synced passkeys are blocked in Settings.",
        ),
        Say(
            "보안 키처럼 동기화되지 않는 패스키로 등록하세요.",
            "Register a passkey that doesn't sync, such as a security key.",
        ),
        "after_fix",
    ),
    "synced_device_in_recovery": (
        "conflict",
        Say(
            "동기화되는 패스키는 등록할 수 없도록 설정되어 있습니다.",
            "Synced passkeys are blocked in Settings.",
        ),
        Say(
            "보안 키처럼 동기화되지 않는 패스키로 등록하세요. 없으면 서버 PC에서 `automaticdb "
            "setup-code --recover --allow-synced`를 실행해 새 코드를 받으세요.",
            "Register a passkey that doesn't sync, such as a security key. If you don't have "
            "one, run `automaticdb setup-code --recover --allow-synced` on the server to get a "
            "new code.",
        ),
        "after_fix",
    ),
    "too_many_devices": (
        "conflict",
        Say(
            "등록할 수 있는 패스키 수를 넘었습니다.",
            "You've reached the maximum number of passkeys.",
        ),
        Say("사용하지 않는 패스키를 삭제하세요.", "Delete passkeys you don't use."),
        "after_fix",
    ),
    "already_registered": (
        "conflict",
        Say("이미 등록된 패스키입니다.", "This passkey is already registered."),
        Say("다른 기기나 보안 키로 등록하세요.", "Use another device or a security key."),
        "after_fix",
    ),
    "no_such_device": (
        "conflict",
        Say("패스키를 찾을 수 없습니다.", "Passkey not found."),
        Say("패스키 목록을 새로고침하세요.", "Reload the list of passkeys."),
        "after_fix",
    ),
    "last_device": (
        "conflict",
        Say(
            "삭제하면 로그인할 수 있는 패스키가 남지 않습니다.",
            "Deleting it would leave no passkey to log in with.",
        ),
        Say("다른 패스키를 먼저 등록하세요.", "Register another passkey first."),
        "after_fix",
    ),
    "no_such_table": (
        "invalid_request",
        Say("없는 표를 선택했습니다.", "The table you chose doesn't exist."),
        Say(
            "표 목록(GET /v1/tables)에서 이름을 확인하세요.",
            "Check the name in the list of tables (GET /v1/tables).",
        ),
        "after_fix",
    ),
    "no_such_column": (
        "column_not_available",
        Say("이 작업을 할 수 없는 컬럼입니다.", "This can't be done with this column."),
        Say("표 설정에서 컬럼을 확인하세요.", "Check the column in Table settings."),
        "after_fix",
    ),
    "table_exists": (
        "conflict",
        Say(
            "같은 이름의 표가 이미 있습니다. 숨긴 표일 수도 있습니다.",
            "A table with this name already exists. It may be hidden.",
        ),
        Say("다른 이름을 입력하세요.", "Use a different name."),
        "after_fix",
    ),
    "column_exists": (
        "conflict",
        Say(
            "같은 이름의 컬럼이 이미 있습니다. 숨긴 컬럼일 수도 있습니다.",
            "A column with this name already exists. It may be hidden.",
        ),
        Say("다른 이름을 입력하세요.", "Use a different name."),
        "after_fix",
    ),
    "table_busy": (
        "unavailable",
        Say("다른 작업이 이 표를 사용하고 있습니다.", "Another task is using this table."),
        Say("잠시 뒤에 다시 시도하세요.", "Try again shortly."),
        "later",
    ),
    "subject_needed": (
        "conflict",
        Say(
            "개인정보가 있는 표입니다. '개인정보 포함 여부'를 먼저 선택해야 합니다.",
            "This table has personal data, so its Personal data setting has to be chosen first.",
        ),
        Say(
            "표 설정에서 '개인정보 포함 여부'를 선택한 뒤 다시 시도하세요.",
            "Choose Personal data in Table settings, then try again.",
        ),
        "after_fix",
    ),
    "subject_not_usable": (
        "conflict",
        Say("선택할 수 없는 항목입니다.", "That choice isn't available."),
        Say(
            "번호를 가리는 컬럼은 선택할 수 없고, 개인정보가 있는 표에는 '개인정보 없음'을 "
            "선택할 수 없습니다.",
            "You can't choose a masked column, and a table with personal data can't be set to "
            "'No personal data'.",
        ),
        "after_fix",
    ),
    "no_such_number_system": (
        "invalid_request",
        Say("번호 종류를 찾을 수 없습니다.", "Kind of ID not found."),
        Say(
            "번호 종류 목록(GET /v1/number-systems)에서 다시 확인하세요.",
            "Check the list of kinds again (GET /v1/number-systems).",
        ),
        "after_fix",
    ),
    "values_do_not_fit": (
        "conflict",
        Say(
            "변환하면 달라지거나 저장할 수 없는 값이 있습니다.",
            "Some values would change or can't be stored as that type.",
        ),
        Say(
            "앞자리 0이나 숫자가 아닌 문자가 있는지 확인하세요. 그런 값이 있으면 텍스트로 두세요.",
            "Check for leading zeros or characters that aren't digits. Keep such values as text.",
        ),
        "after_fix",
    ),
    "history_does_not_fit": (
        "conflict",
        Say(
            "현재 값은 변환할 수 있지만, 이전에 저장한 것을 되돌릴 때 필요한 값은 변환할 수 "
            "없습니다.",
            "Current values fit, but values kept for undoing earlier saves don't.",
        ),
        Say(
            "텍스트로 두거나, 원하는 타입의 컬럼을 새로 추가해 데이터를 다시 저장하세요.",
            "Keep it as text, or add a new column of that type and save the data again.",
        ),
        "after_fix",
    ),
    "type_not_changeable": (
        "invalid_request",
        Say("바로 변환할 수 없는 타입입니다.", "This type can't be converted directly."),
        Say("텍스트로 먼저 바꾼 뒤 다시 시도하세요.", "Change it to text first, then try again."),
        "after_fix",
    ),
    "column_in_use": (
        "conflict",
        Say(
            "다른 곳에서 사용하고 있어 바꿀 수 없는 컬럼입니다.",
            "This column is used elsewhere and can't be changed.",
        ),
        Say(
            "키, 개인을 구분하는 컬럼, 다른 표와 연결된 컬럼, 번호를 가린 컬럼, 프로그램 연동에서 "
            "그룹을 나누는 컬럼인지 확인하세요. 번호를 가리려면 컬럼의 타입이 '텍스트'여야 합니다.",
            "Check whether it's a key, says whose data it is, is linked, has masked numbers, or is "
            "used by a feed to group rows. Numbers can be masked only in text columns.",
        ),
        "after_fix",
    ),
    "column_has_values": (
        "conflict",
        Say(
            "이미 값이 있는 컬럼은 이렇게 바꿀 수 없습니다.",
            "A column that already has values can't be changed this way.",
        ),
        Say(
            "값을 저장한 기록을 되돌린 뒤 변경하고, 데이터를 다시 저장하세요.",
            "Undo what saved those values, make the change, then save the data again.",
        ),
        "after_fix",
    ),
    "relation_not_usable": (
        "conflict",
        Say("연결할 수 없는 표입니다.", "You can't link to that table."),
        Say(
            "키가 하나이고 타입이 같은 표를 선택하세요. 프로그램이 그룹별로 교체하는 표는 선택할 "
            "수 없습니다.",
            "Choose a table with a single key of the same type. Tables that a program replaces "
            "by group can't be linked.",
        ),
        "after_fix",
    ),
    "hidden_too_recently": (
        "conflict",
        Say(
            "숨긴 지 30일이 지나야 영구 삭제할 수 있습니다.",
            "You can delete it permanently 30 days after hiding it.",
        ),
        Say("그전에는 언제든지 복원할 수 있습니다.", "Until then, you can restore it at any time."),
        "later",
    ),
    "number_key_missing": (
        "conflict",
        Say(
            "가려진 번호의 암호화 키가 서버 PC에 없습니다.",
            "The encryption key for masked numbers isn't on the server.",
        ),
        Say(
            "서버 PC의 터미널에서 `automaticdb number-key --restore`를 실행하고, 보관해 둔 키를 "
            "입력하세요.",
            "Run `automaticdb number-key --restore` in a terminal on the server and enter the "
            "key you kept.",
        ),
        "after_fix",
    ),
    "no_such_row": (
        "conflict",
        Say("선택한 행을 찾을 수 없습니다.", "The rows you chose weren't found."),
        Say("표를 새로고침한 뒤 다시 선택하세요.", "Reload the table and choose again."),
        "after_fix",
    ),
    "no_such_feed": (
        "not_found",
        Say("데이터를 찾을 수 없습니다.", "Dataset not found."),
        Say("'프로그램 연동' 목록을 새로고침하세요.", "Reload the list in Feeds."),
        "after_fix",
    ),
    "table_not_loadable": (
        "conflict",
        Say("데이터를 저장할 수 없는 표입니다.", "Data can't be saved to this table."),
        Say(
            "파일이나 프로그램 연동으로 만든 표를 선택하세요.",
            "Choose a table created from a file or a feed.",
        ),
        "after_fix",
    ),
    "columns_needed": (
        "conflict",
        Say(
            "필수 컬럼에 저장할 데이터를 선택하지 않았습니다.",
            "Some required columns have no data.",
        ),
        Say(
            "키와 필수 컬럼마다 받은 데이터의 컬럼을 선택하세요.",
            "Choose an incoming column for the key and each required column.",
        ),
        "after_fix",
    ),
    "keys_needed": (
        "conflict",
        Say(
            "키가 없는 표에는 덮어쓸 수 없습니다.",
            "You can't overwrite rows in a table without a key.",
        ),
        Say(
            "저장 방식에서 '추가'를 선택하거나, 새 표를 만들면서 키를 지정하세요.",
            "Choose Add, or create a new table and set a key.",
        ),
        "after_fix",
    ),
    "groups_not_usable": (
        "conflict",
        Say("이 표에서는 그룹별로 교체할 수 없습니다.", "This table can't be replaced by group."),
        Say(
            "키가 없고 다른 표가 참조하지 않는 표를 선택하세요. 그룹을 나누는 컬럼은 텍스트 "
            "타입이고, 번호를 가리지 않아야 합니다.",
            "Choose a table that has no key and that no other table refers to. Grouping columns "
            "must be text and not masked.",
        ),
        "after_fix",
    ),
    "replace_not_sent": (
        "conflict",
        Say(
            "보내는 프로그램이 그룹별 교체용으로 보낸 데이터가 아닙니다.",
            "The program didn't send this data to be replaced by group.",
        ),
        Say(
            "변경된 행만 보내는 데이터라면 나머지 행이 삭제됩니다. '추가'나 '덮어쓰기'를 "
            "선택하세요.",
            "If it sends only changed rows, all other rows would be deleted. Choose Add or "
            "Overwrite.",
        ),
        "after_fix",
    ),
    "feed_changed": (
        "conflict",
        Say(
            "그사이에 이 데이터의 저장 설정이 바뀌었습니다.",
            "The setup of this data has changed in the meantime.",
        ),
        Say(
            "목록을 다시 열어 바뀐 설정을 확인하세요.",
            "Open the list again and check the new setup.",
        ),
        "after_fix",
    ),
    "feed_asked_again": (
        "conflict",
        Say(
            "그사이에 새 데이터나 설명이 와서 미리 입력한 값이 달라졌습니다.",
            "New data or a new description has arrived and changed what was filled in for you.",
        ),
        Say(
            "목록을 다시 열어 바뀐 값을 확인하세요.",
            "Open the list again and check the new values.",
        ),
        "after_fix",
    ),
    "number_answered": (
        "conflict",
        Say(
            "이 컬럼의 번호 처리 방법이 이미 다르게 설정되어 있습니다.",
            "This column is already set to handle numbers in a different way.",
        ),
        Say(
            "같은 표에 저장하는 데이터라면 같은 방법을 선택하세요. 설정된 방법은 '표'에서 바꿀 수 "
            "있습니다.",
            "Choose the same way for data saved to the same table. You can change the current "
            "setting in Tables.",
        ),
        "after_fix",
    ),
    "table_taken": (
        "conflict",
        Say(
            "그룹별로 교체하는 표에는 한 종류의 데이터만 저장할 수 있습니다.",
            "A table replaced by group can take only one dataset.",
        ),
        Say(
            "다른 표를 선택하거나 새 표를 만드세요. 함께 저장하면 다른 데이터의 행까지 삭제될 수 "
            "있습니다.",
            "Choose another table or create a new one. Sharing this table could delete rows from "
            "other data.",
        ),
        "after_fix",
    ),
    "extensions_not_running": (
        "unavailable",
        Say(
            "확장을 설치하는 프로세스가 응답하지 않습니다.",
            "The process that installs extensions isn't responding.",
        ),
        Say(
            "잠시 뒤에 다시 시도하세요. 계속되면 AutomaticDB를 실행한 터미널의 기록을 확인하세요.",
            "Try again shortly. If it keeps happening, check the log in the terminal where "
            "AutomaticDB is running.",
        ),
        "later",
    ),
    "extension_changed": (
        "conflict",
        Say(
            "그 사이 확장의 상태가 바뀌어 하지 않았습니다.",
            "The extension changed in the meantime, so nothing was done.",
        ),
        Say("확장 화면에서 다시 확인하세요.", "Check the Extensions screen again."),
        "after_fix",
    ),
}
