"""미들웨어의 API."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import NoReturn

import psycopg
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from psycopg_pool import PoolClosed, PoolTimeout
from starlette.exceptions import HTTPException

from automaticdb import __version__
from automaticdb.access.passkey import local_site
from automaticdb.access.permission import DATA_READ
from automaticdb.say import Say, answer_in
from automaticdb.web import (
    admin,
    batches,
    catalog,
    changes,
    extensions,
    feeds,
    loads,
    login,
    query,
    screen,
)
from automaticdb.web.caller import AnyCaller, Token, check_table
from automaticdb.web.envelope import ApiError, Note, failure, new_request_id, success
from automaticdb.web.helper import Helper
from automaticdb.web.invalid import explain, unreadable
from automaticdb.web.programs import Programs
from automaticdb.web.services import make_services

_log = logging.getLogger("uvicorn.error")

_UNAVAILABLE = ApiError(
    "unavailable",
    Say("데이터베이스가 응답하지 않습니다.", "The database isn't responding."),
    where=None,
    what_to_do=Say("잠시 뒤에 다시 시도하세요.", "Try again shortly."),
    retry="later",
)

_NOTHING_DESIGNATED = Note(
    "nothing_designated",
    Say(
        "내보내기를 허용한 컬럼이 없어 토큰으로 볼 수 있는 표가 없습니다. 컬럼별로 내보내기를 "
        "허용하는 기능은 아직 없습니다.",
        "Tokens see no tables, because no column is allowed to be exported. That setting isn't "
        "available yet.",
    ),
)


def create_app() -> FastAPI:
    port = os.environ["AUTOMATICDB_PORT"]
    dedicated = os.environ["AUTOMATICDB_DEDICATED"] == "1"
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    tools = make_services(
        os.environ["AUTOMATICDB_SOCKET"],
        port,
        local_site(port),
        Helper(os.environ["AUTOMATICDB_AI"]),
        Programs(os.environ["AUTOMATICDB_EXTENSIONS"]),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # DB를 기다리지 않는다. DB가 늦게 켜져도 웹은 "답하지 않습니다"라고 답할 수 있다.
        await tools.reader.open(wait=False)
        await tools.state.open(wait=False)
        await tools.loader.open(wait=False)
        naming = asyncio.create_task(tools.namer.run())
        yield
        naming.cancel()
        with suppress(asyncio.CancelledError):
            await naming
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
        responses={"4XX": {"description": "ok가 false이고, error에 사유와 해결 방법이 있습니다."}},
    )
    app.state.services = tools
    app.include_router(login.router)
    app.include_router(admin.router)
    app.include_router(extensions.router)
    app.include_router(loads.router)
    app.include_router(batches.router)
    app.include_router(feeds.router)
    app.include_router(changes.router)
    app.include_router(screen.router)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = new_request_id()
        answer_in(request.headers.get("accept-language"))
        # 이 주소로 부른 것만 받는다.
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if host not in hosts or (origin is not None and origin.lower() not in _origins(hosts)):
            return failure(
                request.state.request_id,
                ApiError(
                    "invalid_request",
                    Say(
                        "이 주소에서 보낸 요청은 받지 않습니다.",
                        "Requests from this address aren't accepted.",
                    ),
                    where=None,
                    what_to_do=Say(
                        f"http://localhost:{port} 로 접속하세요.",
                        f"Use http://localhost:{port} instead.",
                    ),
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
                    Say("처리하지 못했습니다.", "Something went wrong on the server."),
                    where=None,
                    what_to_do=Say(
                        "request_id로 서버의 기록을 확인하세요.",
                        "Look up the request_id in the server log.",
                    ),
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
        return failure(request.state.request_id, explain(first, first["loc"][1:]))

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, error: HTTPException) -> JSONResponse:
        if error.status_code not in (404, 405):
            return failure(request.state.request_id, unreadable(None))
        return failure(
            request.state.request_id,
            ApiError(
                "not_found",
                Say(
                    "없는 주소이거나 지원하지 않는 메서드입니다.",
                    "That address or method doesn't exist.",
                ),
                where=None,
                what_to_do=Say(
                    "GET /v1/openapi.json에서 사용할 수 있는 주소를 확인하세요.",
                    "See the available addresses at GET /v1/openapi.json.",
                ),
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
                Note(
                    "no_person",
                    Say(
                        "아직 등록된 사용자가 없습니다. `automaticdb setup-code`를 실행하세요.",
                        "No one is registered yet. Run `automaticdb setup-code`.",
                    ),
                )
            )
        if not dedicated:
            notes.append(
                Note(
                    "shared_account",
                    Say(
                        "일반 사용자 계정으로 실행 중입니다. 이 계정으로 실행한 다른 프로그램도 "
                        "데이터를 읽고 바꿀 수 있습니다.",
                        "Running under a regular user account. Other programs run by this "
                        "account can also read and change the data.",
                    ),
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
                Note(
                    "truncated",
                    Say(
                        f"결과가 더 있지만 {body.limit}행까지만 보냈습니다. 조건을 추가하거나 "
                        f"limit을 {query.MAX_ROWS}까지 늘리세요.",
                        f"Only the first {body.limit} rows are included. Add conditions or raise "
                        f"limit, up to {query.MAX_ROWS}.",
                    ),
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
            Say(
                "내보내기를 허용한 컬럼이 없는 표입니다.",
                "This table has no columns allowed to be exported.",
            ),
            where=where,
            what_to_do=Say(
                "GET /v1/tables에서 이 토큰으로 볼 수 있는 표를 확인하세요.",
                "See the tables this token can read at GET /v1/tables.",
            ),
            retry="no",
        )

    return app


def _origins(hosts: set[str]) -> set[str]:
    return {f"http://{host}" for host in hosts}
