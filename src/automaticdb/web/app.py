"""미들웨어의 API."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout
from starlette.exceptions import HTTPException

from automaticdb import __version__
from automaticdb.layout import DATABASE
from automaticdb.postgres import READER_ROLE
from automaticdb.web import catalog, query
from automaticdb.web.envelope import ApiError, failure, new_request_id, note, success

_log = logging.getLogger("uvicorn.error")

_UNAVAILABLE = ApiError(
    "unavailable",
    "DB가 답하지 않습니다.",
    where=None,
    what_to_do="잠시 뒤에 다시 부르세요.",
    retry="later",
)


def create_app() -> FastAPI:
    port = os.environ["AUTOMATICDB_PORT"]
    dedicated = os.environ["AUTOMATICDB_DEDICATED"] == "1"
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    pool = AsyncConnectionPool(
        kwargs={
            "host": os.environ["AUTOMATICDB_SOCKET"],
            "port": 5432,
            "dbname": DATABASE,
            "user": READER_ROLE,
            "autocommit": True,
        },
        min_size=1,
        max_size=5,
        timeout=5,
        check=AsyncConnectionPool.check_connection,
        open=False,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # DB를 기다리지 않는다. DB가 늦게 켜져도 웹은 "답하지 않습니다"라고 답할 수 있다.
        await pool.open(wait=False)
        yield
        await pool.close()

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
        first = error.errors()[0]["loc"]
        return failure(request.state.request_id, _unreadable_request(_where(first)))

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
        async with pool.connection() as conn:
            await conn.execute("SELECT 1")
        notes = [note("no_login", "아직 로그인이 없습니다. 실제 자료를 넣지 마세요.")]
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

    @app.get("/v1/tables")
    async def tables(request: Request) -> JSONResponse:
        async with pool.connection() as conn:
            return success(request.state.request_id, {"tables": await catalog.list_tables(conn)})

    @app.get("/v1/tables/{name}")
    async def table(request: Request, name: str) -> JSONResponse:
        async with pool.connection() as conn:
            found = await catalog.read_table(conn, name, "name")
        return success(
            request.state.request_id,
            {
                "name": found.name,
                "label": found.label,
                "row_meaning": found.row_meaning,
                "description": found.description,
                "columns": [column.describe() for column in found.columns],
            },
        )

    @app.post("/v1/query")
    async def run_query(request: Request, body: query.QueryRequest) -> JSONResponse:
        async with pool.connection() as conn:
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


def _where(location: tuple[int | str, ...]) -> str | None:
    """`("body", "where", 0, "op")`를 `where[0].op`로 적는다."""
    text = ""
    for part in location[1:]:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else str(part)
    return text or None
