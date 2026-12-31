"""요청을 처리할 때 쓰는 것. 웹이 켜질 때 한 번 만든다."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request
from psycopg_pool import AsyncConnectionPool

from automaticdb.access.passkey import Site
from automaticdb.layout import DATABASE
from automaticdb.postgres import LOADER_ROLE, READER_ROLE, STATE_ROLE, WEB_POOL_SIZE
from automaticdb.web.helper import Helper
from automaticdb.web.namer import Namer
from automaticdb.web.programs import Programs


@dataclass(frozen=True)
class Services:
    #: 로그인한 사람의 조회에만 쓴다. 토큰으로 온 요청은 이 계정으로 읽지 않는다.
    reader: AsyncConnectionPool
    #: 로그인 상태와 일감.
    state: AsyncConnectionPool
    #: 받은 행을 검사하고 넣는다.
    loader: AsyncConnectionPool
    #: 이름을 지어 주는 AI와, 거기에 미리 물어 두는 일.
    helper: Helper
    namer: Namer
    #: 함께 쓰는 프로그램.
    programs: Programs
    site: Site
    #: 쿠키는 포트를 가리지 않으므로 이름에 포트를 넣는다.
    cookie: str


def _pool(folder: str, role: str, size: int = WEB_POOL_SIZE) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        kwargs={
            "host": folder,
            "port": 5432,
            "dbname": DATABASE,
            "user": role,
            "autocommit": True,
        },
        min_size=1,
        max_size=size,
        timeout=5,
        check=AsyncConnectionPool.check_connection,
        open=False,
    )


def make_services(
    folder: str, port: str, site: Site, helper: Helper, programs: Programs
) -> Services:
    # 하나는 AI에게 묻는 동안 쓴다.
    loader = _pool(folder, LOADER_ROLE, WEB_POOL_SIZE + 1)
    return Services(
        reader=_pool(folder, READER_ROLE),
        state=_pool(folder, STATE_ROLE),
        loader=loader,
        helper=helper,
        namer=Namer(loader, helper),
        programs=programs,
        site=site,
        cookie=f"automaticdb_{port}",
    )


def services(request: Request) -> Services:
    found: Services = request.app.state.services
    return found
