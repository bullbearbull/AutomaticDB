"""같은 컴퓨터의 AI에게 부탁한다. 켜져 있지 않거나 답하지 않아도 나머지는 그대로 된다."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Literal

from automaticdb.ai.llama import ANSWER_LIMIT_S, READY_LIMIT_S

_QUICK_S = 5.0
_LONGEST_LINE = 1024 * 1024

_UNREACHABLE = {"state": "unavailable", "why": "not_running"}


@dataclass(frozen=True)
class Helper:
    #: AI 프로세스가 듣는 소켓. AI 없이 켰으면 비어 있다.
    socket: str

    async def status(self) -> dict[str, Any]:
        return await self._ask({"do": "status"}, _QUICK_S) or _UNREACHABLE

    async def change(self, do: Literal["use", "drop"]) -> dict[str, Any]:
        # 받던 것을 멈추고 지울 때까지 기다린다.
        return await self._ask({"do": do}, 90) or _UNREACHABLE

    async def name(self, asked: dict[str, Any]) -> dict[str, Any] | None:
        """지은 이름. 답을 받지 못했으면 None."""
        answer = await self._ask({"do": "name", **asked}, READY_LIMIT_S + ANSWER_LIMIT_S + 30)
        return answer["names"] if answer else None

    async def _ask(self, body: dict[str, Any], limit_s: float) -> dict[str, Any] | None:
        if not self.socket:
            return None
        try:
            async with asyncio.timeout(limit_s):
                reader, writer = await asyncio.open_unix_connection(
                    self.socket, limit=_LONGEST_LINE
                )
                try:
                    writer.write(json.dumps(body, ensure_ascii=False).encode() + b"\n")
                    await writer.drain()
                    answer: dict[str, Any] = json.loads(await reader.readline())
                    return answer
                finally:
                    writer.close()
        except (OSError, ValueError):
            # 시간이 다 된 것(TimeoutError)도 OSError다.
            return None
