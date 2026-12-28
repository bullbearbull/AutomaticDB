"""프로그램이 보낸 새 컬럼을, 사람이 보기 전에 채운다. 화면과 AI에게 묻는 일이 함께 쓴다."""

from __future__ import annotations

from typing import Any

import psycopg

from automaticdb.loading.recommend import Known, recommend

COLUMNS = """
    (SELECT coalesce(jsonb_object_agg(one.key, e.name), '{}')
     FROM jsonb_each_text(f.columns) one
     LEFT JOIN catalog.column_entry e
         ON e.column_id = one.value::bigint AND e.hidden_at IS NULL) AS columns
"""
#: 물어 둔 것과, 그것을 먼저 채우는 데에 쓰는 것.
ASKED = f"""
    SELECT f.feed_id, f.service, f.dataset, f.proposal, {COLUMNS},
           t.name AS table, t.hidden_at IS NOT NULL AS table_hidden,
           d.told AS described, g.names AS guess
    FROM load.feed f
    LEFT JOIN catalog.table_entry t USING (table_id)
    LEFT JOIN load.description d USING (service, dataset, target)
    LEFT JOIN load.guess g USING (feed_id)
"""


async def find_unnamed(
    conn: psycopg.AsyncConnection, feeds: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """먼저 채울 값을 적고, 이름이나 등급을 아무도 알리지 않아 AI에게 물을 컬럼을 찾는다."""
    await _fill_in(conn, feeds)
    found = []
    for feed in feeds:
        guessed = (feed["guess"] or {"columns": {}})["columns"]
        columns = [
            {
                "name": column["name"],
                "type": column["filled"]["type"],
                "label": column["filled"]["label"],
            }
            for column in (feed["proposal"] or {"columns": []})["columns"]
            if "filled" in column
            and column["name"] not in guessed
            and (
                not column["filled"]["label"]
                or column["filled"]["from"]["sensitivity"] not in ("sender", "known")
            )
        ]
        if columns:
            found.append((feed, columns))
    return found


async def _fill_in(conn: psycopg.AsyncConnection, feeds: list[dict[str, Any]]) -> None:
    """물어 둔 컬럼 가운데 처음 보는 것마다, 먼저 채워 둘 값을 적는다.

    넣던 표가 없어졌으면 모두 처음 보는 것과 같다.
    """
    described = {feed["feed_id"]: _take_columns(feed) for feed in feeds}
    asked = [
        (feed, column)
        for feed in feeds
        if feed["proposal"]
        for column in feed["proposal"]["columns"]
        if not feed["table"] or feed["table_hidden"] or column["name"] not in feed["columns"]
    ]
    known = await _find_known(conn, {(feed["service"], c["name"]) for feed, c in asked})
    for feed, column in asked:
        column["filled"] = recommend(
            column,
            known.get((feed["service"], column["name"])),
            described[feed["feed_id"]].get(column["name"]),
            (feed["guess"] or {"columns": {}})["columns"].get(column["name"]),
            is_key=column["name"] in feed["proposal"]["keys"],
        )


def _take_columns(feed: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """프로그램이 미리 알린 컬럼의 설명을 꺼내고, 화면에서 볼 것만 남긴다."""
    told = feed["described"] or {}
    columns = {column["name"]: column for column in told.pop("columns", [])}
    # 그런 번호가 아니라고 적은 까닭. 이것만으로 답이 되지 않고, 사람이 보고 답한다.
    told["reasons"] = {name: one["reason"] for name, one in columns.items() if "reason" in one}
    feed["described"] = told
    return columns


async def _find_known(
    conn: psycopg.AsyncConnection, wanted: set[tuple[str, str]]
) -> dict[tuple[str, str], Known]:
    """같은 프로그램이 같은 이름으로 보내 온 컬럼을 앞서 어떻게 정했는가. 숨긴 컬럼에서도 배운다."""
    if not wanted:
        return {}
    services, names = zip(*wanted, strict=True)
    cursor = await conn.execute(
        """
        SELECT DISTINCT ON (f.service, one.key) f.service, one.key, e.label, e.description, e.unit,
               format_type(a.atttypid, -1),
               -- 자료마다 다르게 정했으면 등급은 가장 높은 것을 따른다.
               max(e.sensitivity) OVER (PARTITION BY f.service, one.key),
               first_value(e.replacement) OVER (
                   PARTITION BY f.service, one.key
                   ORDER BY e.replacement IS NULL OR e.replacement = 'keep', f.confirmed_at DESC),
               e.is_key
        FROM load.feed f
        CROSS JOIN LATERAL jsonb_each_text(f.columns) one
        JOIN unnest(%s::text[], %s::text[]) asked (service, name)
            ON asked.service = f.service AND asked.name = one.key
        JOIN catalog.column_entry e
            ON e.column_id = one.value::bigint AND e.table_id = f.table_id
        JOIN catalog.table_entry t ON t.table_id = e.table_id
        JOIN pg_attribute a ON a.attrelid = to_regclass('business.' || t.name)
            AND a.attname = e.name AND NOT a.attisdropped
        ORDER BY f.service, one.key, e.hidden_at IS NOT NULL, f.confirmed_at DESC, f.feed_id
        """,
        [list(services), list(names)],
    )
    return {
        (service, name): Known(
            label, description, unit, kind, level, hiding if hiding != "keep" else None, is_key
        )
        for (
            service,
            name,
            label,
            description,
            unit,
            kind,
            level,
            hiding,
            is_key,
        ) in await cursor.fetchall()
    }
