"""프로그램이 미리 알린 데이터의 이름과 뜻을 두고 꺼낸다."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from automaticdb.loading.description import Description, to_keep
from automaticdb.say import Say
from automaticdb.web.pieces import Sender
from automaticdb.web.staging import conflict

#: 데이터의 이름만 바꿔 가며 디스크를 채우지 못하게, 모두 더해 이만큼까지 둔다.
_MOST_KEPT = 2000
_MOST_BYTES = 50 * 1024 * 1024
#: 토큰 하나가 자리를 다 써서 다른 프로그램이 알리지 못하게 하지 않는다.
_SHARE = 4


def _same_meaning(kept: dict[str, Any]) -> dict[str, Any]:
    """차례와 빈 칸은 뜻이 아니다. 같은 뜻을 다시 알리면 같은 것으로 둔다."""
    if "renewed" in kept:
        kept["renewed"] = sorted(set(kept["renewed"]))
    columns = kept.get("columns", [])
    for column in columns:
        if not column.get("unit"):
            column.pop("unit", None)
    kept["columns"] = sorted(columns, key=lambda column: column["name"]) if columns else columns
    if not kept["columns"]:
        kept.pop("columns", None)
    return kept


async def keep_description(
    conn: psycopg.AsyncConnection, sender: Sender, told: Description
) -> None:
    """앞에 알린 것은 새것으로 바꾼다. 하나라도 안 되면 모두 두지 않는다."""
    for index, one in enumerate(told.datasets):
        sender.check(one.target, f"datasets[{index}].target")
    async with conn.transaction():
        # 함께 온 것끼리 서로를 기다리거나, 함께 한도를 넘지 않게 하나씩 한다.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('automaticdb.description'))")
        # 데이터가 오지 않는 설명은 오래 두지 않는다. 다시 알리면 다시 적는다.
        await conn.execute(
            """
            DELETE FROM load.description d
            WHERE told_at < now() - interval '30 days' AND NOT EXISTS (
                SELECT 1 FROM load.feed f
                WHERE (f.service, f.dataset, f.target) = (d.service, d.dataset, d.target))
            """
        )
        await conn.cursor().executemany(
            """
            INSERT INTO load.description AS d (service, dataset, target, told, token_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (service, dataset, target) DO UPDATE
                SET told = excluded.told, token_id = excluded.token_id, told_at = now()
                -- 수집할 때마다 같은 것을 다시 알려도 새로 쓰지 않는다.
                WHERE d.told <> excluded.told
            """,
            [
                (
                    told.service,
                    one.dataset,
                    one.target,
                    Jsonb(_same_meaning(to_keep(one))),
                    sender.token.token_id,
                )
                for one in told.datasets
            ],
        )
        # 이 토큰이 알린 것은 몫만큼 불려 세어, 모두의 한도와 토큰의 한도를 함께 본다.
        cursor = await conn.execute(
            """
            SELECT greatest(count(*), count(*) FILTER (WHERE token_id = %(token)s) * %(share)s),
                   greatest(sum(size), sum(size) FILTER (WHERE token_id = %(token)s) * %(share)s)
            FROM (SELECT token_id, pg_column_size(told) AS size FROM load.description) one
            """,
            {"token": sender.token.token_id, "share": _SHARE},
        )
        count, size = await cursor.fetchone() or (0, 0)
        if count > _MOST_KEPT or size > _MOST_BYTES:
            raise conflict(
                Say(
                    "설명을 받아 둔 데이터가 너무 많아 더 받지 않습니다.",
                    "Too many datasets have been described, so no more are accepted.",
                ),
                Say(
                    "데이터의 이름을 매번 새로 짓고 있지 않은지 확인하세요. 설명 없이도 데이터를 "
                    "보낼 수 있습니다.",
                    "Check that dataset names aren't generated anew each time. Data can be sent "
                    "without a description.",
                ),
                "datasets",
            )
