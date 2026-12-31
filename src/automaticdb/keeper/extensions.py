"""확장을 놓고, 되돌리고, 지우라고 놓는 프로세스에 시킨다.

그 소켓에는 집행만 닿는다. 놓는 프로세스는 자기가 출처를 확인해 둔 바로 그 파일일 때만 따른다.
"""

from __future__ import annotations

import time
from typing import Any

import psycopg
from pydantic import BaseModel

from automaticdb.access.change import GoBackExtension, InstallExtension, RemoveExtension
from automaticdb.ask import ask_and_wait
from automaticdb.extension.known import EXTENSIONS
from automaticdb.keeper.database import Refusal, record

ExtensionChange = InstallExtension | GoBackExtension | RemoveExtension

_ANSWER_LIMIT_S = 3.0
#: 놓는 쪽이 이 안에 시작하지 못하면 하지 않는다. 거절한 뒤에 뒤늦게 하면 안 되므로 위보다 짧다.
_START_LIMIT_S = 1.5


class _Taken(BaseModel):
    taken: bool


def apply(
    conn: psycopg.Connection, order: str, account_id: int, change: ExtensionChange
) -> dict[str, Any]:
    """시키기만 하고 끝나기를 기다리지 않는다. 어디까지 했는지는 웹이 물어 보여 준다."""
    name = EXTENSIONS[change.extension].name
    match change:
        case InstallExtension():
            told = f"{name} {change.version} 설치를 허용했습니다."
        case GoBackExtension():
            told = f"{name}을(를) {change.version} 버전으로 되돌리도록 허용했습니다."
        case RemoveExtension():
            also = "저장한 자료도 함께 " if change.forget else ""
            told = f"{name}을(를) {also}삭제하도록 허용했습니다."
    # 시킨 뒤에 기록하지 못하는 일이 없게 먼저 적는다. 거절되면 이 기록도 되돌린다.
    record(conn, account_id, change.action, change.model_dump(exclude={"action"}), told)
    asked = {
        "do": change.action.removeprefix("extension."),
        "until": time.monotonic() + _START_LIMIT_S,
        **change.model_dump(),
    }
    answer = ask_and_wait(order, asked, _ANSWER_LIMIT_S, _Taken)
    if answer is None:
        raise Refusal("extensions_not_running")
    if not answer.taken:
        raise Refusal("extension_changed")
    return {"extension": change.extension}
