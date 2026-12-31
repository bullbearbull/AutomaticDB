"""함께 쓰는 프로그램(확장). 찾아보고 켜고 끄는 일이다. 놓고 지우는 일은 기기로 다시 확인한다."""

from __future__ import annotations

import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from automaticdb.access.change import ExtensionKey
from automaticdb.access.permission import SETTINGS_MANAGE
from automaticdb.extension.known import EXTENSIONS
from automaticdb.say import Say
from automaticdb.web.caller import LoggedIn
from automaticdb.web.envelope import ApiError, success
from automaticdb.web.services import services

router = APIRouter(prefix="/v1/admin/extensions", tags=["확장"])


async def _answer(request: Request, key: str) -> JSONResponse:
    told = await services(request).programs.tell(EXTENSIONS[key])
    return success(request.state.request_id, told)


@router.get("", summary="설치할 수 있는 확장과 그 상태")
async def list_extensions(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    programs = services(request).programs
    told = [await programs.tell(one) for one in EXTENSIONS.values()]
    shared = os.environ["AUTOMATICDB_DEDICATED"] != "1"
    return success(request.state.request_id, {"extensions": told, "shared_account": shared})


# 여기부터는 쓰는 버전을 바꾸지 않으므로 기기 확인을 묻지 않는다.
@router.post("/{key}/look", summary="PyPI에서 새 버전을 찾아 받고, 출처를 확인한다")
async def look(request: Request, person: LoggedIn, key: ExtensionKey) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    await services(request).programs.look(key)
    return await _answer(request, key)


@router.post("/{key}/cancel", summary="찾거나 설치하던 것을 그만둔다")
async def cancel(request: Request, person: LoggedIn, key: ExtensionKey) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    await services(request).programs.cancel(key)
    return await _answer(request, key)


@router.post("/{key}/start", summary="멈춰 둔 확장을 켠다")
async def start(request: Request, person: LoggedIn, key: ExtensionKey) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    await services(request).programs.turn(key, "start")
    return await _answer(request, key)


@router.post("/{key}/stop", summary="확장을 멈춘다. 다시 켤 때까지 멈춰 있다")
async def stop(request: Request, person: LoggedIn, key: ExtensionKey) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    await services(request).programs.turn(key, "stop")
    return await _answer(request, key)


@router.post("/{key}/open", summary="확장의 화면을 여는 주소. 이 PC에서만 열린다")
async def open_screen(request: Request, person: LoggedIn, key: ExtensionKey) -> JSONResponse:
    person.require(SETTINGS_MANAGE)
    url = await services(request).programs.open(key)
    if url is None:
        raise ApiError(
            "unavailable",
            Say(
                f"{EXTENSIONS[key].name}이(가) 실행 중이 아닙니다.",
                f"{EXTENSIONS[key].name} isn't running.",
            ),
            where=None,
            what_to_do=Say(
                "잠시 뒤에 다시 시도하세요. 멈춰 두었으면 먼저 시작하세요.",
                "Try again shortly. If you stopped it, start it first.",
            ),
            retry="later",
        )
    return success(request.state.request_id, {"url": url})
