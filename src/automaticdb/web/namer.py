"""이름 없이 온 새 컬럼의 이름을 AI에게 미리 물어 둔다. 사람이 목록을 열기 전에 끝나는 것이 좋다."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from automaticdb.ai.names import MOST_ASKED, MOST_LETTERS
from automaticdb.web.filling import ASKED, WANTED, find_unnamed
from automaticdb.web.helper import Helper, Names

_log = logging.getLogger("uvicorn.error")

#: 깨우는 것이 없어도 이만큼마다 본다. 모델을 다 내려받은 때나 다시 물을 때가 된 것을 안다.
_LOOK_S = 60.0
#: 다른 웹이 묻고 있으면 이만큼 뒤에 다시 본다. 그 웹이 보지 못하고 끝낸 것이 있을 수 있다.
_LOOK_AGAIN_S = 5.0


class Namer:
    def __init__(self, loader: AsyncConnectionPool, helper: Helper) -> None:
        self._loader = loader
        self._helper = helper
        self._woken = asyncio.Event()

    def wake(self) -> None:
        self._woken.set()

    async def run(self) -> None:
        # 다시 켰으면 고쳤을 수 있다.
        is_new = True
        while True:
            self._woken.clear()
            wait_s = _LOOK_S
            try:
                if is_new:
                    await self.start_over()
                    is_new = False
                if await self._is_ready() and not await self._name_all():
                    wait_s = _LOOK_AGAIN_S
            except (psycopg.Error, PoolTimeout, PoolClosed) as error:
                # 오류의 문구에는 데이터의 값이 섞일 수 있다. 종류만 남긴다.
                _log.warning("이름을 묻지 못했습니다: %s", type(error).__qualname__)
            try:
                async with asyncio.timeout(wait_s):
                    await self._woken.wait()
            except TimeoutError:
                continue

    async def start_over(self) -> None:
        """답을 받지 못해 미루어 둔 것을 다시 묻게 한다."""
        async with self._loader.connection() as conn:
            await conn.execute(
                "UPDATE load.guess SET tries = 0, not_before = now() WHERE tries > 0"
            )
        self.wake()

    async def _is_ready(self) -> bool:
        return (await self._helper.status()).state == "ready"

    async def _name_all(self) -> bool:
        """물을 것이 없을 때까지 하나씩 묻고 적는다. 다른 웹이 묻고 있으면 거짓."""
        async with self._loader.connection() as conn:
            # 모델은 하나뿐이므로 웹 하나만 묻는다. 묻던 웹이 죽으면 접속이 끊겨 저절로 풀린다.
            cursor = await conn.execute("SELECT pg_try_advisory_lock(hashtext('load.guess'))")
            got = await cursor.fetchone()
            if got is None or not got[0]:
                return False
            try:
                while await self._is_ready():
                    asked = await _choose(conn)
                    if asked is None:
                        break
                    feed_id = asked.pop("feed_id")
                    names = await self._helper.name(asked)
                    if names is None:
                        await _put_off(conn, feed_id)
                    else:
                        await _keep(conn, feed_id, names)
            finally:
                await conn.execute("SELECT pg_advisory_unlock_all()")
        return True


async def _choose(conn: psycopg.AsyncConnection) -> dict[str, Any] | None:
    """다음에 물을 데이터 하나를 고르고, 몇 컬럼을 묻는지 적는다."""
    async with conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"{ASKED} WHERE f.proposal IS NOT NULL AND {WANTED} ORDER BY f.proposed_at, f.feed_id"
        )
        waiting = await cursor.fetchall()
    for feed, unnamed in await find_unnamed(conn, waiting):
        columns = _take_some(unnamed)
        await conn.execute(
            """
            INSERT INTO load.guess (feed_id, asked) VALUES (%s, %s)
            ON CONFLICT (feed_id) DO UPDATE
                SET asked = excluded.asked
                        + CASE WHEN guess.asked_on = current_date THEN guess.asked ELSE 0 END,
                    asked_on = current_date
            """,
            [feed["feed_id"], len(columns)],
        )
        return {
            "feed_id": feed["feed_id"],
            "program": feed["service"],
            "dataset": feed["dataset"],
            "keys": feed["proposal"]["keys"][:MOST_ASKED],
            "columns": columns,
        }
    return None


def _take_some(unnamed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """한 번에 물을 만큼. 이름이 길면 답도 길어져 제때 끝나지 않으므로 더 적게 묻는다."""
    letters = 0
    for count, column in enumerate(unnamed[:MOST_ASKED]):
        letters += len(column["name"])
        if count and letters > MOST_LETTERS:
            return unnamed[:count]
    return unnamed[:MOST_ASKED]


async def _put_off(conn: psycopg.AsyncConnection, feed_id: int) -> None:
    """답을 받지 못했다. 점점 뜸하게 묻고, 그동안은 받은 이름을 그대로 쓴다."""
    await conn.execute(
        """
        UPDATE load.guess SET tries = tries + 1,
            not_before = now() + CASE tries WHEN 0 THEN interval '1 minute'
                                            WHEN 1 THEN interval '10 minutes'
                                            ELSE interval '1 day' END
        WHERE feed_id = %s
        """,
        [feed_id],
    )


async def _keep(conn: psycopg.AsyncConnection, feed_id: int, names: Names) -> None:
    """앞서 물은 컬럼의 이름에 더하고, 이제 오지 않는 컬럼은 지운다.

    이미 정한 표의 이름과 행의 뜻은 그대로 두고, 비어 있던 것은 이번 답으로 채운다.
    """
    told = names.model_dump()
    await conn.execute(
        """
        UPDATE load.guess SET tries = 0, not_before = now(),
            names = jsonb_build_object(
                'label', coalesce(nullif(names ->> 'label', ''), %(names)s::jsonb ->> 'label'),
                'row_meaning', coalesce(nullif(names ->> 'row_meaning', ''),
                                        %(names)s::jsonb ->> 'row_meaning', ''),
                'columns', (
                    SELECT coalesce(jsonb_object_agg(one.key, one.value), '{}')
                    FROM jsonb_each(names -> 'columns' || %(columns)s::jsonb) one
                    WHERE one.key IN (
                        SELECT asked.value ->> 'name'
                        FROM load.feed f, jsonb_array_elements(f.proposal -> 'columns') asked
                        WHERE f.feed_id = %(feed_id)s)))
        WHERE feed_id = %(feed_id)s
        """,
        {"names": Jsonb(told), "columns": Jsonb(told["columns"]), "feed_id": feed_id},
    )
