"""같은 컴퓨터의 AI에게 부탁한다. 켜져 있지 않거나 답하지 않아도 나머지는 그대로 된다."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, Field

from automaticdb.access.change import Label
from automaticdb.ai.llama import ANSWER_LIMIT_S, READY_LIMIT_S

_QUICK_S = 2.0
#: 목록을 그리는 사람을 오래 기다리게 하지 않는다. AI는 다른 일에 자리를 내주므로, 바쁜 컴퓨터에서는
#: 멀쩡해도 조금 늦게 답한다.
_GLANCE_S = 1.0
_LONGEST_LINE = 1024 * 1024


class Status(BaseModel):
    state: Literal["unavailable", "off", "loading", "ready", "failed"]
    why: (
        Literal["not_built", "small_memory", "not_running", "no_space", "network", "wrong_file"]
        | None
    ) = None
    memory: int | None = None
    model: str = ""
    size: int = 0
    uses: int = 0
    done: int = 0
    #: 모델은 있는데, 마지막에 부탁한 이름을 짓지 못했다.
    trouble: bool = False


class _Column(BaseModel):
    label: Label | None
    personal: bool


class Names(BaseModel):
    label: Label | None
    row_meaning: Annotated[str, Field(max_length=60)]
    columns: dict[str, _Column]


class _Named(BaseModel):
    names: Names | None


_Shape = TypeVar("_Shape", bound=BaseModel)

_UNREACHABLE = Status(state="unavailable", why="not_running")


class Helper:
    def __init__(self, socket: str) -> None:
        #: AI 프로세스가 듣는 소켓. AI 없이 켰으면 비어 있다.
        self._socket = socket
        self._last = _UNREACHABLE

    async def status(self) -> Status:
        self._last = await self._ask({"do": "status"}, _QUICK_S, Status) or _UNREACHABLE
        return self._last

    async def glance(self) -> Status:
        """바로 답하지 않으면 앞서 들은 것."""
        try:
            async with asyncio.timeout(_GLANCE_S):
                return await self.status()
        except TimeoutError:
            return self._last

    async def change(self, do: Literal["use", "drop"]) -> Status:
        # 받던 것을 멈추고 지울 때까지 기다린다.
        return await self._ask({"do": do}, 90, Status) or _UNREACHABLE

    async def name(self, asked: dict[str, Any]) -> Names | None:
        """지은 이름. 답을 받지 못했거나 물은 컬럼을 모두 답하지 않았으면 None."""
        limit_s = READY_LIMIT_S + ANSWER_LIMIT_S + 30
        answer = await self._ask({"do": "name", **asked}, limit_s, _Named)
        if answer is None or answer.names is None:
            return None
        is_whole = answer.names.columns.keys() == {one["name"] for one in asked["columns"]}
        return answer.names if is_whole else None

    async def _ask(
        self, body: dict[str, Any], limit_s: float, shape: type[_Shape]
    ) -> _Shape | None:
        if not self._socket:
            return None
        try:
            async with asyncio.timeout(limit_s):
                reader, writer = await asyncio.open_unix_connection(
                    self._socket, limit=_LONGEST_LINE
                )
                try:
                    writer.write(json.dumps(body, ensure_ascii=False).encode() + b"\n")
                    await writer.drain()
                    # AI는 다른 계정으로 돈다. 정해 둔 모양의 답만 받는다.
                    return shape.model_validate_json(await reader.readline())
                finally:
                    writer.close()
        except (OSError, ValueError):
            # 시간이 다 된 것(TimeoutError)도 OSError다.
            return None
