"""미들웨어의 API."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import NoReturn

import psycopg
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from psycopg_pool import PoolClosed, PoolTimeout
from starlette.exceptions import HTTPException

from automaticdb import __version__
from automaticdb.access.change import UNUSABLE_NAME
from automaticdb.access.passkey import local_site
from automaticdb.access.permission import DATA_READ
from automaticdb.loading.plan import BAD_TABLE
from automaticdb.web import admin, catalog, changes, loads, login, query, screen
from automaticdb.web.caller import AnyCaller, Token, check_table
from automaticdb.web.envelope import ApiError, failure, new_request_id, note, success
from automaticdb.web.services import make_services

_log = logging.getLogger("uvicorn.error")

_UNAVAILABLE = ApiError(
    "unavailable",
    "DB가 답하지 않습니다.",
    where=None,
    what_to_do="잠시 뒤에 다시 부르세요.",
    retry="later",
)

_NOTHING_DESIGNATED = note(
    "nothing_designated",
    "내보내기로 정한 컬럼이 없어 토큰으로 볼 수 있는 표가 없습니다. "
    "컬럼마다 내보내기를 정하는 기능은 아직 없습니다.",
)


def create_app() -> FastAPI:
    port = os.environ["AUTOMATICDB_PORT"]
    dedicated = os.environ["AUTOMATICDB_DEDICATED"] == "1"
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    tools = make_services(os.environ["AUTOMATICDB_SOCKET"], port, local_site(port))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # DB를 기다리지 않는다. DB가 늦게 켜져도 웹은 "답하지 않습니다"라고 답할 수 있다.
        await tools.reader.open(wait=False)
        await tools.state.open(wait=False)
        await tools.loader.open(wait=False)
        yield
        await tools.reader.close()
        await tools.state.close()
        await tools.loader.close()

    app = FastAPI(
        title="AutomaticDB",
        version=__version__,
        lifespan=lifespan,
        # 기본 설명 화면은 외부 CDN에서 스크립트를 받는다.
        docs_url=None,
        redoc_url=None,
        openapi_url="/v1/openapi.json",
        responses={"4XX": {"description": "ok가 false이고 error에 까닭과 할 일이 있다."}},
    )
    app.state.services = tools
    app.include_router(login.router)
    app.include_router(admin.router)
    app.include_router(loads.router)
    app.include_router(changes.router)
    app.include_router(screen.router)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = new_request_id()
        # 이 주소로 부른 것만 받는다.
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if host not in hosts or (origin is not None and origin.lower() not in _origins(hosts)):
            return failure(
                request.state.request_id,
                ApiError(
                    "invalid_request",
                    "이 주소에서 온 요청은 받지 않습니다.",
                    where=None,
                    what_to_do=f"http://localhost:{port} 로 부르세요.",
                    retry="no",
                ),
                status=403,
            )
        # 기기는 localhost라는 이름에 묶어 등록한다. 숫자 주소로 열면 쓸 수 없다.
        if request.method == "GET" and request.url.path == "/" and host.startswith("127."):
            return RedirectResponse(f"{tools.site.origin}/", status_code=307)
        try:
            return await call_next(request)
        except Exception as error:
            # 오류의 문구에는 데이터의 값이 섞일 수 있다. 종류만 남긴다.
            _log.error("%s: %s", request.state.request_id, type(error).__qualname__)
            return failure(
                request.state.request_id,
                ApiError(
                    "internal_error",
                    "처리하지 못했습니다.",
                    where=None,
                    what_to_do="request_id와 함께 서버의 기록을 확인하세요.",
                    retry="no",
                ),
            )

    @app.exception_handler(ApiError)
    async def on_api_error(request: Request, error: ApiError) -> JSONResponse:
        return failure(request.state.request_id, error)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(PoolClosed)
    @app.exception_handler(psycopg.OperationalError)
    async def on_database_down(request: Request, _error: Exception) -> JSONResponse:
        return failure(request.state.request_id, _UNAVAILABLE)

    @app.exception_handler(RequestValidationError)
    async def on_invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # 기본 처리는 받은 본문을 그대로 돌려준다. 어디가 틀렸는지만 알린다.
        first = error.errors()[0]
        where = _where(first["loc"])
        if first["type"] == UNUSABLE_NAME:
            return failure(request.state.request_id, _unusable_name(where))
        if first["type"] == BAD_TABLE:
            # 이쪽이 미리 적어 둔 문구다. 받은 값은 들어 있지 않다.
            return failure(
                request.state.request_id,
                ApiError(
                    "invalid_request",
                    first["ctx"]["message"],
                    where=where,
                    what_to_do="알려 준 것을 고쳐서 다시 보내세요.",
                    retry="after_fix",
                ),
            )
        return failure(request.state.request_id, _unreadable_request(where))

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, error: HTTPException) -> JSONResponse:
        if error.status_code not in (404, 405):
            return failure(request.state.request_id, _unreadable_request(None))
        return failure(
            request.state.request_id,
            ApiError(
                "not_found",
                "그런 주소나 방법이 없습니다.",
                where=None,
                what_to_do="GET /v1/openapi.json 에서 쓸 수 있는 주소를 확인하세요.",
                retry="no",
            ),
            status=error.status_code,
        )

    @app.get("/v1/health")
    async def health(request: Request) -> JSONResponse:
        async with tools.state.connection() as conn:
            someone = await conn.execute("SELECT 1 FROM access.account LIMIT 1")
            registered = await someone.fetchone() is not None
        notes = []
        if not registered:
            notes.append(
                note(
                    "no_person",
                    "아직 등록한 사람이 없습니다. `automaticdb setup-code`를 실행하세요.",
                )
            )
        if not dedicated:
            notes.append(
                note(
                    "shared_account",
                    "사용자 계정으로 돌고 있습니다. "
                    "이 계정으로 켠 다른 프로그램도 데이터를 읽고 바꿀 수 있습니다.",
                )
            )
        return success(
            request.state.request_id,
            {"version": __version__, "accounts": "dedicated" if dedicated else "user"},
            notes,
        )

    @app.get("/v1/tables", summary="쓸 수 있는 표")
    async def tables(request: Request, caller: AnyCaller) -> JSONResponse:
        caller.require(DATA_READ)
        if isinstance(caller, Token):
            return success(request.state.request_id, {"tables": []}, [_NOTHING_DESIGNATED])
        async with tools.reader.connection() as conn:
            return success(request.state.request_id, {"tables": await catalog.list_tables(conn)})

    @app.get("/v1/tables/{name}", summary="표와 컬럼의 뜻")
    async def table(request: Request, caller: AnyCaller, name: str) -> JSONResponse:
        caller.require(DATA_READ)
        if isinstance(caller, Token):
            await refuse_token(caller, name, "name")
        async with tools.reader.connection() as conn:
            found = await catalog.read_table(conn, name, "name")
        return success(
            request.state.request_id,
            {
                "name": found.name,
                "label": found.label,
                "row_meaning": found.row_meaning,
                "description": found.description,
                "subject": found.subject,
                "accepts_files": found.accepts_files,
                "columns": [column.describe() for column in found.columns],
            },
        )

    exact = APIRouter(route_class=query.ExactRoute)

    @exact.post("/v1/query", summary="조회")
    async def run_query(
        request: Request, caller: AnyCaller, body: query.QueryRequest
    ) -> JSONResponse:
        caller.require(DATA_READ)
        if isinstance(caller, Token):
            await refuse_token(caller, body.table, "table")
        async with tools.reader.connection() as conn:
            found = await catalog.read_table(conn, body.table, "table")
            data, more = await query.run(conn, found, body)
        notes = []
        if more:
            notes.append(
                note(
                    "truncated",
                    f"{body.limit}행까지만 담았습니다. 뒤에 더 있습니다. "
                    f"조건을 더하거나 limit을 {query.MAX_ROWS}까지 늘리세요.",
                )
            )
        return success(request.state.request_id, data, notes)

    app.include_router(exact)

    async def refuse_token(token: Token, name: str, where: str) -> NoReturn:
        """토큰의 답은 밖으로 나갈 수 있다. 내보내기로 정한 컬럼이 아직 없어 줄 것이 없다."""
        async with tools.state.connection() as conn:
            await check_table(conn, token, name, where)
        raise ApiError(
            "table_not_available",
            "내보내기로 정한 컬럼이 없는 표입니다.",
            where=where,
            what_to_do="GET /v1/tables 로 이 토큰이 쓸 수 있는 표를 확인하세요.",
            retry="no",
        )

    return app


def _origins(hosts: set[str]) -> set[str]:
    return {f"http://{host}" for host in hosts}


def _unreadable_request(where: str | None) -> ApiError:
    return ApiError(
        "invalid_request",
        "요청의 모양이 맞지 않습니다.",
        where=where,
        what_to_do="GET /v1/openapi.json 에서 요청의 모양을 확인하세요.",
        retry="after_fix",
    )


def _unusable_name(where: str | None) -> ApiError:
    return ApiError(
        "invalid_request",
        "쓸 수 없는 이름입니다.",
        where=where,
        what_to_do="한 글자 이상 적고, 이어 붙인 이모지, 줄바꿈, 보통이 아닌 빈칸은 빼세요.",
        retry="after_fix",
    )


def _where(location: tuple[int | str, ...]) -> str | None:
    """`("body", "where", 0, "op")`를 `where[0].op`로 적는다."""
    text = ""
    for part in location[1:]:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else str(part)
    return text or None
