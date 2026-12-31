"""확장을 놓는 프로세스와 켜는 프로세스에 묻는다. 답하지 않아도 나머지는 그대로 된다."""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, Field

from automaticdb.ask import ask
from automaticdb.extension.install import Failure, Step
from automaticdb.extension.known import Extension
from automaticdb.extension.manifest import Misfit
from automaticdb.extension.run import State

_Shape = TypeVar("_Shape", bound=BaseModel)
_QUICK_S = 3.0
#: 하던 일이나 확장이 멈출 때까지 기다린다.
_STOP_S = 20.0


class _Offer(BaseModel):
    version: str
    sha256: str
    released_at: str
    #: 정식 버전이 아니다.
    trial: bool


class _Skipped(BaseModel):
    version: str
    why: Misfit


class _Placed(BaseModel):
    """놓는 쪽의 답."""

    version: str | None
    released_at: str | None
    before: str | None
    withdrawn: bool
    broken: bool
    step: Step | None
    failure: Failure | None
    offer: _Offer | None
    #: 가장 새 버전인데 맞지 않아 건너뛴 것.
    skipped: _Skipped | None
    checked_at: str | None


class _Run(BaseModel):
    """켜는 쪽의 답."""

    state: State


class _Opened(BaseModel):
    port: Annotated[int, Field(ge=1024, le=65535)]
    token: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{32,128}$")]


class Programs:
    def __init__(self, folder: str) -> None:
        #: 비어 있으면 확장을 돌릴 계정이 없다.
        self._folder = folder

    async def tell(self, extension: Extension) -> dict[str, Any]:
        known = {
            "key": extension.key,
            "name": extension.name,
            "package": extension.package,
            "repository": extension.repository,
        }
        if not self._folder:
            return {**known, "why": "no_account"}
        placed = await self._install(extension.key, "status", _QUICK_S)
        run = await self._run(extension.key, "status", _QUICK_S, _Run)
        if placed is None or run is None:
            return {**known, "why": "not_running"}
        return {**known, "why": None, **placed.model_dump(), "state": run.state}

    async def look(self, key: str) -> None:
        await self._install(key, "look", _QUICK_S)

    async def cancel(self, key: str) -> None:
        await self._install(key, "cancel", _STOP_S)

    async def turn(self, key: str, do: Literal["start", "stop"]) -> None:
        await self._run(key, do, _STOP_S, _Run)

    async def open(self, key: str) -> str | None:
        opened = await self._run(key, "open", _QUICK_S, _Opened)
        if opened is None:
            return None
        # 확장은 토큰을 쿠키로 바꾸고 주소에서 지운다.
        return f"http://127.0.0.1:{opened.port}/?token={opened.token}"

    async def _install(self, key: str, do: str, limit_s: float) -> _Placed | None:
        asked = {"do": do, "extension": key}
        return await ask(self._socket("install"), asked, limit_s, _Placed)

    async def _run(self, key: str, do: str, limit_s: float, shape: type[_Shape]) -> _Shape | None:
        return await ask(self._socket(key), {"do": do}, limit_s, shape)

    def _socket(self, name: str) -> str:
        return f"{self._folder}/{name}/ask.sock" if self._folder else ""
