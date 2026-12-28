"""이름 없이 온 새 컬럼의 이름을 AI에게 미리 물어 둔다. 사람이 목록을 열기 전에 끝나는 것이 좋다."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from automaticdb.ai.llama import ANSWER_LIMIT_S, READY_LIMIT_S
from automaticdb.ai.names import MOST_ASKED
from automaticdb.web.filling import ASKED, find_unnamed
from automaticdb.web.helper import Helper

_log = logging.getLogger("uvicorn.error")

#: 깨우는 것이 없어도 이만큼마다 본다. 모델을 다 내려받은 때나 다시 물을 때가 된 것을 안다.
_LOOK_S = 60.0
#: 묻던 웹이 죽었으면 이만큼 뒤에 다른 웹이 묻는다.
_LEASE = timedelta(seconds=READY_LIMIT_S + ANSWER_LIMIT_S + 60)
#: 답을 받지 못하면 점점 뜸하게 묻는다. 끝까지 받지 못하면 받은 이름을 그대로 쓴다.
_WAITS = (timedelta(minutes=1), timedelta(minutes=10), timedelta(days=1))


class Namer:
    def __init__(self, loader: AsyncConnectionPool, helper: Helper) -> None:
        self._loader = loader
        self._helper = helper
        self._woken = asyncio.Event()

    def wake(self) -> None:
        self._woken.set()

    async def run(self) -> None:
        while True:
            self._woken.clear()
            try:
                while await self._name_one():
                    pass
            except (psycopg.Error, PoolTimeout, PoolClosed) as error:
                # 오류의 문구에는 데이터의 값이 섞일 수 있다. 종류만 남긴다.
                _log.warning("이름을 묻지 못했습니다: %s", type(error).__qualname__)
            try:
                async with asyncio.timeout(_LOOK_S):
                    await self._woken.wait()
            except TimeoutError:
                continue

    async def _name_one(self) -> bool:
        """하나를 묻고 적는다. 물을 것이 없으면 거짓."""
        if (await self._helper.status())["state"] != "ready":
            return False
        async with self._loader.connection() as conn, conn.transaction():
            asked = await _claim(conn)
        if asked is None:
            return False
        feed_id, tries = asked.pop("feed_id"), asked.pop("tries")
        try:
            names = await self._helper.name(asked)
        except asyncio.CancelledError:
            # 웹이 꺼지고 있다. 다시 켰을 때 기다리지 않고 바로 묻게 돌려놓는다.
            async with self._loader.connection() as conn:
                await conn.execute(
                    "UPDATE load.guess SET asking = false, tries = tries - 1, not_before = now()"
                    " WHERE feed_id = %s",
                    [feed_id],
                )
            raise
        async with self._loader.connection() as conn, conn.transaction():
            if names is None:
                await conn.execute(
                    "UPDATE load.guess SET asking = false, not_before = now() + %s"
                    " WHERE feed_id = %s",
                    [_WAITS[min(tries, len(_WAITS)) - 1], feed_id],
                )
            else:
                await _keep(conn, feed_id, names)
        return True


async def _claim(conn: psycopg.AsyncConnection) -> dict[str, Any] | None:
    """다음에 물을 데이터 하나를 맡는다. 모델은 하나뿐이므로 웹 하나만 묻는다."""
    # 두 웹이 함께 맡지 않게 한다. 묻는 동안에는 잠그지 않는다.
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('load.guess'))")
    async with conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"""
            {ASKED}
            WHERE f.proposal IS NOT NULL AND coalesce(g.not_before <= now(), true)
              AND NOT EXISTS (SELECT FROM load.guess WHERE asking AND not_before > now())
            ORDER BY f.proposed_at, f.feed_id
            """
        )
        waiting = await cursor.fetchall()
    for feed, unnamed in await find_unnamed(conn, waiting):
        cursor_made = await conn.execute(
            """
            INSERT INTO load.guess (feed_id, asking, tries, not_before)
            VALUES (%s, true, 1, now() + %s)
            ON CONFLICT (feed_id) DO UPDATE
                SET asking = true, tries = guess.tries + 1, not_before = excluded.not_before
            RETURNING tries
            """,
            [feed["feed_id"], _LEASE],
        )
        made = await cursor_made.fetchone()
        assert made is not None
        return {
            "feed_id": feed["feed_id"],
            "tries": made[0],
            "program": feed["service"],
            "dataset": feed["dataset"],
            "keys": feed["proposal"]["keys"][:MOST_ASKED],
            "columns": unnamed[:MOST_ASKED],
        }
    return None


async def _keep(conn: psycopg.AsyncConnection, feed_id: int, names: dict[str, Any]) -> None:
    """앞서 물은 컬럼의 이름에 더한다. 표의 이름은 처음 지은 것을 그대로 둔다."""
    await conn.execute(
        """
        UPDATE load.guess SET asking = false, tries = 0, not_before = now(),
            names = %(names)s::jsonb || names
                || jsonb_build_object('columns', names -> 'columns' || %(columns)s::jsonb)
        WHERE feed_id = %(feed_id)s
        """,
        {"names": Jsonb(names), "columns": Jsonb(names["columns"]), "feed_id": feed_id},
    )
