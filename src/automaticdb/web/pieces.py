"""프로그램이 보낸 조각 하나를 검사하고 표에 넣는다.

조각마다 트랜잭션 하나다. 처음 온 자료와 모양이 바뀐 자료는 사람이 확정할 때까지 넣지 않는다.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from automaticdb.loading.announcement import AnnouncedTable, Announcement
from automaticdb.loading.csv_file import MOST_COLUMNS
from automaticdb.loading.lines import NumbersSeen, Rows, UnreadableLines, prepare_lines
from automaticdb.loading.plan import Mode
from automaticdb.loading.rows import Target
from automaticdb.web.caller import Token, out_of_scope
from automaticdb.web.envelope import ApiError
from automaticdb.web.load_sql import Column, LoadSql, Table, read_table
from automaticdb.web.staging import (
    GONE_SHARE,
    WRONG_SHARE,
    as_checked,
    busy,
    conflict,
    drop_repeats,
    hold_table,
    invalid,
    make_seal,
    put,
    read_counts,
    seals,
    set_aside,
    stage,
)

Stop = Literal[
    "numbers_found",
    "too_many_wrong",
    "too_many_superseded",
    "too_many_deleted",
    "emptied",
    "missing_columns",
    "wrong_and_deleted",
]

#: 지워지는 행이 이만큼도 안 되면 몇 퍼센트이든 묻지 않는다.
_FEW_GONE = 100
#: 확정하지 않은 자료를 이만큼까지 받는다. 이름만 바꿔 가며 화면을 채우지 못하게 한다.
_MOST_UNCONFIRMED = 200
#: 시계가 조금 어긋난 것은 봐준다. 먼 앞날의 것을 받으면 그 뒤로 온 것이 모두 옛것이 된다.
_CLOCK_SLACK = timedelta(days=1)

#: 답에 싣는 센 수.
_COUNTS = (
    "rows_read",
    "row_count",
    "added",
    "changed",
    "unchanged",
    "deleted",
    "kept_newer",
    "rejected",
    "quarantined",
    "superseded",
    "same_twice",
    "missing_columns",
)


@dataclass(frozen=True)
class Sender:
    """넣기 전용 토큰과, 그 토큰이 부를 수 있는 표의 이름."""

    token: Token
    targets: frozenset[str]

    def check(self, target: str) -> None:
        if target not in self.targets:
            raise out_of_scope(
                "이 토큰의 범위에 없는 표입니다.",
                "토큰을 발급할 때 target_table의 이름을 적었는지 확인하세요.",
                "tables[0].target_table",
            )


@dataclass(frozen=True)
class _Feed:
    """되풀이해 오는 자료와 사람이 확정한 것."""

    feed_id: int
    #: 확정하지 않았거나 지운 표이면 None.
    table: str | None
    hidden: bool
    mode: Mode | None
    #: 보내는 쪽이 부르는 이름마다 넣을 컬럼의 번호. 넣지 않기로 했으면 None.
    columns: dict[str, int | None]
    proposal: dict[str, Any] | None

    def name_of(self, column: Column) -> str:
        """보내는 쪽이 부르는 이름."""
        return next((k for k, v in self.columns.items() if v == column.column_id), column.name)


@dataclass
class _Fit:
    """받은 컬럼을 확정한 표에 맞춘 것."""

    filled: list[Column] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)
    #: 확정할 때는 있었는데 이번에 오지 않은 컬럼. 보내는 쪽이 부르는 이름이다.
    missing: list[str] = field(default_factory=list)
    #: 넣을 수 없는 까닭과 그 컬럼.
    reasons: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)


async def take(
    conn: psycopg.AsyncConnection, sender: Sender, told: Announcement, rows: Rows
) -> dict[str, Any]:
    """알림과 행을 함께 받아 넣는다. 번호가 같은 조각은 한 번만 넣는다."""
    _check(sender, told)
    async with conn.transaction():
        before = await _find(conn, told)
        if before is not None and (answer := await _known(conn, told, before)) is not None:
            return answer
        return await _work(conn, sender, told, rows, before)


async def announce(
    conn: psycopg.AsyncConnection, sender: Sender, told: Announcement
) -> dict[str, Any]:
    """행을 나눠 보낼 조각을 알린다. 넣을 수 없는 것이면 행을 받기 전에 답한다."""
    _check(sender, told)
    async with conn.transaction():
        before = await _find(conn, told)
        if before is not None and (answer := await _known(conn, told, before)) is not None:
            return answer
        feed = await _find_feed(conn, sender, told)
        table = await read_table(conn, feed.table) if feed.table else None
        fit = _fit(feed, table, told.table)
        if fit.reasons and told.table.row_count:
            return await _ask(conn, feed, told, fit, before)
        batch_id = await _claim(conn, sender, told, feed, before)
        await conn.execute(
            # 다시 알렸으면 그때부터 하루를 기다린다.
            "UPDATE load.batch SET status = 'open', plan = %s, report = '{}', created_at = now()"
            " WHERE batch_id = %s",
            [Jsonb(told.model_dump(mode="json")), batch_id],
        )
        return await _open_answer(conn, told, batch_id)


async def finish(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    batch: dict[str, Any],
    rows: Rows,
) -> dict[str, Any]:
    """나눠 보낸 조각을 넣는다. `batch`는 이 트랜잭션에서 잠그고 읽은 것이다."""
    told = Announcement.model_validate_json(batch["plan"])
    return await _work(conn, sender, told, rows, batch)


async def read_piece(
    conn: psycopg.AsyncConnection, sender: Sender, batch_id: int, *, lock: bool = False
) -> dict[str, Any]:
    cursor = await conn.cursor(row_factory=dict_row).execute(
        sql.SQL(
            """
            SELECT b.batch_id, b.run_id, b.piece_no, b.status, b.report, b.accepted, b.feed_id,
                   b.announced, b.plan::text AS plan
            FROM load.batch b JOIN load.feed f USING (feed_id)
            WHERE b.batch_id = %s AND f.target = ANY (%s) {}
            """
        ).format(sql.SQL("FOR UPDATE OF b" if lock else "")),
        [batch_id, list(sender.targets)],
    )
    batch = await cursor.fetchone()
    if batch is None:
        raise ApiError(
            "not_found",
            "그런 조각이 없습니다.",
            where="batch_id",
            what_to_do="알리고 하루 안에 끝내지 않은 것은 지워집니다. 알리는 것부터 다시 하세요.",
            retry="after_fix",
        )
    return batch


async def answer_for(conn: psycopg.AsyncConnection, batch: dict[str, Any]) -> dict[str, Any]:
    """적어 둔 조각의 답."""
    received = None
    if batch["status"] == "open":
        cursor = await conn.execute(
            "SELECT part_no FROM load.part WHERE batch_id = %s ORDER BY part_no",
            [batch["batch_id"]],
        )
        received = [row[0] for row in await cursor.fetchall()]
    report = batch["report"]
    waiting = batch["status"] == "waiting"
    answer = {
        "run_id": batch["run_id"],
        "piece_no": batch["piece_no"],
        "batch_id": batch["batch_id"],
        "state": batch["status"],
        "reasons": report["stops"] if waiting else [],
        "columns": report["columns"] if waiting else [],
        "report": {name: report[name] for name in _COUNTS} if report else None,
    }
    return answer if received is None else {**answer, "received_parts": received}


def _check(sender: Sender, told: Announcement) -> None:
    sender.check(told.table.target_table)
    if told.source.collected_at > datetime.now(UTC) + _CLOCK_SLACK:
        raise invalid(
            "수집한 때가 앞날입니다.",
            "보내는 컴퓨터와 서버의 시계를 확인하세요.",
            "source.collected_at",
        )


async def _find(conn: psycopg.AsyncConnection, told: Announcement) -> dict[str, Any] | None:
    cursor = await conn.cursor(row_factory=dict_row).execute(
        """
        SELECT batch_id, run_id, piece_no, status, report, accepted, feed_id, announced
        FROM load.batch WHERE service = %s AND run_id = %s AND piece_no = %s FOR UPDATE
        """,
        [told.source.service, told.source.run_id, told.source.piece_no],
    )
    return await cursor.fetchone()


async def _known(
    conn: psycopg.AsyncConnection, told: Announcement, before: dict[str, Any]
) -> dict[str, Any] | None:
    """전에 받은 조각의 답. 이제 넣을 수 있는 것이면 None."""
    if before["announced"] != told.digest():
        raise conflict(
            "같은 번호로 다른 내용을 이미 받았습니다.",
            "새로 수집한 것이면 run_id를 새로 만들어 보내세요.",
            "source.piece_no",
        )
    if before["status"] == "open" or (
        before["status"] == "waiting" and await _answered(conn, before)
    ):
        return None
    return await answer_for(conn, before)


async def _answered(conn: psycopg.AsyncConnection, before: dict[str, Any]) -> bool:
    """멈춘 까닭에 사람이 답했는가."""
    if before["accepted"] is not None:
        return True
    if before["report"]["stops"] != ["numbers_found"]:
        return False
    cursor = await conn.execute(
        """
        SELECT 1 FROM load.feed f, jsonb_each_text(f.columns) one
        JOIN catalog.column_entry e ON e.column_id = one.value::bigint
        WHERE f.feed_id = %s AND one.key = ANY (%s)
          AND e.replacement IS NULL AND e.hidden_at IS NULL
        LIMIT 1
        """,
        [before["feed_id"], before["report"]["columns"]],
    )
    return await cursor.fetchone() is None


async def _find_feed(conn: psycopg.AsyncConnection, sender: Sender, told: Announcement) -> _Feed:
    """이 조각이 속한 자료. 처음 온 것이면 적어 둔다."""
    named = [told.source.service, told.source.dataset, told.table.target_table]
    for _ in range(2):
        cursor = await conn.execute(
            """
            SELECT f.feed_id, t.name, t.hidden_at IS NOT NULL, f.mode, f.columns, f.proposal
            FROM load.feed f LEFT JOIN catalog.table_entry t USING (table_id)
            WHERE f.service = %s AND f.dataset = %s AND f.target = %s
            """,
            named,
        )
        row = await cursor.fetchone()
        if row is not None:
            return _Feed(*row)
        cursor = await conn.execute(
            """
            INSERT INTO load.feed (service, dataset, target, account_id)
            SELECT %s, %s, %s, %s
            WHERE (SELECT count(*) FROM load.feed WHERE table_id IS NULL) < %s
            ON CONFLICT DO NOTHING
            """,
            [*named, sender.token.account_id, _MOST_UNCONFIRMED],
        )
    raise conflict(
        "확정하지 않은 자료가 너무 많아 새 자료를 받지 않습니다.",
        "화면의 프로그램 자료에서 앞의 것을 먼저 확정하세요.",
        "source.dataset",
    )


def _fit(feed: _Feed, table: Table | None, told: AnnouncedTable) -> _Fit:
    """받은 컬럼을 사람이 확정한 표에 맞춘다."""
    if feed.table is None:
        return _Fit(reasons=["new_table"])
    if table is None:
        return _Fit(reasons=["table_not_available"])
    fit = _Fit()
    if not told.row_count:
        # 행이 없으면 컬럼도 맞출 것이 없다.
        return fit
    names = [column.target_column for column in told.columns]
    new = [name for name in names if name not in feed.columns]
    by_id = {c.column_id: c for c in table.columns if not c.generated}
    for index, name in enumerate(names):
        column = by_id.get(feed.columns.get(name) or 0)
        # 넣지 않기로 했거나 숨긴 컬럼은 버린다.
        if column is not None:
            fit.filled.append(column)
            fit.targets.append(
                Target(
                    index,
                    name,
                    column.name,
                    column.type,
                    column.is_key,
                    column.required,
                    column.replacement,
                )
            )
    fit.missing = [
        name
        for name, column_id in feed.columns.items()
        if column_id in by_id and by_id[column_id] not in fit.filled
    ]
    needed = [feed.name_of(c) for c in by_id.values() if c.required and c not in fit.filled]
    if new:
        fit.reasons.append("new_columns")
    if needed:
        fit.reasons.append("missing_required")
    fit.columns = new + needed
    return fit


async def _ask(
    conn: psycopg.AsyncConnection,
    feed: _Feed,
    told: Announcement,
    fit: _Fit,
    before: dict[str, Any] | None,
) -> dict[str, Any]:
    """받은 모양을 화면에 올린다. 행은 저장하지 않는다."""
    cursor = await conn.execute(
        "SELECT proposal FROM load.feed WHERE feed_id = %s FOR UPDATE", [feed.feed_id]
    )
    row = await cursor.fetchone()
    shown = row[0] if row else None
    wanted = {
        "reasons": fit.reasons,
        "missing": [name for name in fit.columns if name in feed.columns],
        "mode": told.table.mode,
        "keys": list(told.table.keys),
        "columns": _merge(shown["columns"] if shown else [], told.table),
    }
    if wanted != shown:
        await conn.execute(
            "UPDATE load.feed SET proposal = %s, proposed_at = now() WHERE feed_id = %s",
            [Jsonb(wanted), feed.feed_id],
        )
    return {
        "run_id": told.source.run_id,
        "piece_no": told.source.piece_no,
        "batch_id": before["batch_id"] if before else None,
        "state": "waiting",
        "reasons": fit.reasons,
        "columns": fit.columns,
        "report": None,
    }


def _merge(shown: list[dict[str, Any]], told: AnnouncedTable) -> list[dict[str, Any]]:
    """컬럼은 조각마다 다를 수 있다. 지금까지 온 것을 모두 모아 한 번에 묻는다."""
    columns = {column["name"]: column for column in shown}
    now = {
        column.target_column: {
            "name": column.target_column,
            "source": column.source_column,
            "type": column.kind,
            "required": not column.nullable,
            "sensitivity": column.sensitivity,
            "pii_types": list(column.pii_types),
        }
        for column in told.columns
    }
    columns |= now
    return list(columns.values() if len(columns) <= MOST_COLUMNS else now.values())


async def _claim(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    told: Announcement,
    feed: _Feed,
    before: dict[str, Any] | None,
) -> int:
    """이 조각을 대장에 적는다."""
    if before is not None:
        return int(before["batch_id"])
    piece = told.source
    cursor = await conn.execute(
        """
        INSERT INTO load.batch
            (account_id, token_id, feed_id, table_name, mode, source_name, source_sha256,
             service, run_id, piece_no, slice, collected_at, announced, anchor)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (service, run_id, piece_no) DO NOTHING RETURNING batch_id
        """,
        [
            sender.token.account_id,
            sender.token.token_id,
            feed.feed_id,
            feed.table or told.table.target_table,
            feed.mode or told.table.mode,
            piece.dataset,
            bytes.fromhex(piece.content_sha256),
            piece.service,
            piece.run_id,
            piece.piece_no,
            piece.slice,
            piece.collected_at,
            told.digest(),
            Jsonb(piece.anchor.model_dump(mode="json")) if piece.anchor else None,
        ],
    )
    row = await cursor.fetchone()
    if row is None:
        # 같은 조각이 방금 다른 연결로 들어왔다. 다시 보내면 그 답을 받는다.
        raise busy()
    return int(row[0])


async def _open_answer(
    conn: psycopg.AsyncConnection, told: Announcement, batch_id: int
) -> dict[str, Any]:
    return await answer_for(
        conn,
        {
            "run_id": told.source.run_id,
            "piece_no": told.source.piece_no,
            "batch_id": batch_id,
            "status": "open",
            "report": {},
        },
    )


async def _work(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    told: Announcement,
    rows: Rows,
    before: dict[str, Any] | None,
) -> dict[str, Any]:
    """행을 검사하고, 멈출 까닭이 없으면 넣는다."""
    feed = await _find_feed(conn, sender, told)
    mode = feed.mode or told.table.mode
    table = await read_table(conn, feed.table) if feed.table else None
    fit = _fit(feed, table, told.table)
    nothing = not told.table.row_count
    if nothing and (mode != "replace" or feed.table is None):
        # 넣을 것도 지울 것도 없다.
        await _read_all(rows, told)
        batch_id = await _claim(conn, sender, told, feed, before)
        return await _settle(conn, told, batch_id, "loaded", _count_nothing(told))
    if table is None or fit.reasons:
        return await _ask(conn, feed, told, fit, before)
    if feed.proposal is not None and "new_columns" not in feed.proposal["reasons"]:
        # 물었던 것이 저절로 풀렸다.
        await conn.execute(
            "UPDATE load.feed SET proposal = NULL, proposed_at = NULL WHERE feed_id = %s",
            [feed.feed_id],
        )
    batch_id = await _claim(conn, sender, told, feed, before)
    numbers = await _stage(conn, batch_id, told, fit, rows)
    if numbers:
        report = _count_nothing(told) | {"stops": ["numbers_found"], "columns": numbers}
        return await _settle(conn, told, batch_id, "waiting", report)

    held = await hold_table(conn, table.name, "tables[0].target_table")
    fresh = _fit(feed, held, told.table)
    if as_checked(fresh.filled) != as_checked(fit.filled):
        # 검사하는 사이에 컬럼의 설정이 바뀌었다.
        raise busy()
    if mode != "append" and await _has_newer(conn, feed, held, told):
        return await _settle(conn, told, batch_id, "outdated", _count_nothing(told))
    steps = LoadSql(
        held,
        fresh.filled,
        batch_id,
        earlier=await _find_earlier(conn, feed, held, told) if mode == "replace" else None,
        newer=await _find_newer(conn, held, told) if mode != "append" else None,
    )
    report = await _examine(conn, batch_id, steps, held, fresh, mode, told)
    if not _accepted(report, before["accepted"] if before else None):
        return await _settle(conn, told, batch_id, "waiting", report)
    await put(conn, steps, mode, fresh.filled)
    await conn.execute(
        "UPDATE load.batch SET table_id = %s, table_name = %s, mode = %s WHERE batch_id = %s",
        [held.table_id, held.name, mode, batch_id],
    )
    return await _settle(conn, told, batch_id, "loaded", report)


async def _read_all(rows: Rows, told: Announcement) -> None:
    try:
        await asyncio.to_thread(rows.skip)
    except UnreadableLines as error:
        raise unreadable_rows(error) from error
    _verify(rows, told)


async def _stage(
    conn: psycopg.AsyncConnection, batch_id: int, told: Announcement, fit: _Fit, rows: Rows
) -> list[str]:
    """행을 대기 표에 넣는다. 신분 번호의 모양이 든 컬럼이 있으면 그 이름을 돌려준다."""
    seal = await make_seal(conn, batch_id, fit.filled)
    numbers: list[str] = []
    try:
        # 번호를 찾으면 넣던 것을 되돌리고, 찾았다는 것만 적는다.
        async with conn.transaction():
            width = len(told.table.columns)
            await stage(conn, batch_id, prepare_lines(rows, width, fit.targets, seal))
    except NumbersSeen as seen:
        numbers = seen.columns
    except UnreadableLines as error:
        raise unreadable_rows(error) from error
    _verify(rows, told)
    return numbers


def unreadable_rows(error: UnreadableLines) -> ApiError:
    return ApiError(
        "too_large" if error.too_large else "invalid_request",
        error.message,
        where="rows",
        what_to_do=error.what_to_do,
        retry="after_fix",
    )


def _verify(rows: Rows, told: Announcement) -> None:
    if rows.count != told.table.row_count:
        raise invalid(
            "알린 행의 수와 온 행의 수가 다릅니다.",
            "조각을 처음부터 다시 만들어 보내세요.",
            "tables[0].row_count",
        )
    if rows.sha256 != told.source.content_sha256:
        raise invalid(
            "알린 해시와 온 행의 해시가 다릅니다.",
            "압축하기 전의 줄을 줄바꿈까지 이어 붙여 SHA-256을 재고 다시 보내세요.",
            "source.content_sha256",
        )


async def _has_newer(
    conn: psycopg.AsyncConnection, feed: _Feed, table: Table, told: Announcement
) -> bool:
    """자료의 같은 부분에 더 나중에 수집한 것이 이미 들어 있는가."""
    cursor = await conn.execute(
        "SELECT 1 FROM load.batch WHERE feed_id = %s AND slice = %s AND status = 'loaded'"
        " AND collected_at > %s AND table_id = %s LIMIT 1",
        [feed.feed_id, told.source.slice, told.source.collected_at, table.table_id],
    )
    return await cursor.fetchone() is not None


async def _find_earlier(
    conn: psycopg.AsyncConnection, feed: _Feed, table: Table, told: Announcement
) -> list[int]:
    cursor = await conn.execute(
        "SELECT batch_id FROM load.batch WHERE feed_id = %s AND slice = %s AND status = 'loaded'"
        " AND table_id = %s",
        [feed.feed_id, told.source.slice, table.table_id],
    )
    return [row[0] for row in await cursor.fetchall()]


async def _find_newer(conn: psycopg.AsyncConnection, table: Table, told: Announcement) -> list[int]:
    cursor = await conn.execute(
        "SELECT batch_id FROM load.batch"
        " WHERE table_id = %s AND status = 'loaded' AND collected_at > %s",
        [table.table_id, told.source.collected_at],
    )
    return [row[0] for row in await cursor.fetchall()]


def _count_nothing(told: Announcement) -> dict[str, Any]:
    """넣지 않은 조각의 결과."""
    table = told.table
    return {
        "rows_read": table.rows_read,
        "row_count": table.row_count,
        "added": 0,
        "changed": 0,
        "unchanged": 0,
        "deleted": 0,
        "kept_newer": 0,
        "rejected": {},
        "quarantined": table.quarantined.count,
        "superseded": table.superseded,
        "same_twice": 0,
        "missing_columns": [],
        "stops": [],
        "columns": [],
    }


async def _examine(
    conn: psycopg.AsyncConnection,
    batch_id: int,
    steps: LoadSql,
    table: Table,
    fit: _Fit,
    mode: Mode,
    told: Announcement,
) -> dict[str, Any]:
    """틀린 행을 빼고, 넣으면 무엇이 달라지는지 센다."""
    report = _count_nothing(told)
    keyed = any(c.is_key for c in fit.filled)
    for statement in steps.orphans():
        await conn.execute(statement)
    if keyed:
        report["same_twice"] = await drop_repeats(conn, steps, mode)
    rejected = await set_aside(conn, batch_id)
    report["superseded"] += rejected.pop("superseded", 0)
    report["rejected"] = rejected
    if mode == "replace" and fit.filled and not keyed and not any(seals(c) for c in fit.filled):
        # 잠근 원래 값은 견줄 수 없다. 그런 표는 모두 새로 넣는다.
        # 견줄 글자에는 색인이 없어, 행마다 하나씩 찾으면 끝나지 않을 수 있다.
        await conn.execute("SET LOCAL enable_nestloop = off")
        await conn.execute(steps.pair_same())
        await conn.execute("SET LOCAL enable_nestloop = on")
    added, changed, same = await read_counts(conn, steps.compare())
    if keyed and mode != "append":
        (report["kept_newer"],) = await read_counts(conn, steps.count_kept())
    report["added"], report["changed"] = added, changed
    report["unchanged"] = same - report["kept_newer"]
    report["missing_columns"] = fit.missing
    there = lost = 0
    if mode == "replace":
        report["deleted"], there = await read_counts(conn, steps.count_gone())
        absent = [c.name for c in table.columns if not c.generated and c not in fit.filled]
        if absent and there and fit.filled:
            (lost,) = await read_counts(conn, steps.count_lost(absent))
    report["stops"] = _find_stops(report, there, lost)
    if "missing_columns" in report["stops"]:
        report["columns"] = fit.missing
    return report


def _find_stops(report: dict[str, Any], there: int, lost: int) -> list[Stop]:
    """사람에게 물어야 하는 까닭. `there`는 바꾸려는 부분에 지금 있는 행의 수다."""
    stops: list[Stop] = []
    allowed = report["rows_read"] * WRONG_SHARE
    wrong = sum(report["rejected"].values()) + report["quarantined"]
    gone = report["deleted"]
    if wrong > allowed:
        stops.append("too_many_wrong")
    if report["superseded"] > allowed:
        stops.append("too_many_superseded")
    if there and not report["added"] + report["changed"] + report["unchanged"]:
        stops.append("emptied")
    elif gone > max(there * GONE_SHARE, _FEW_GONE):
        stops.append("too_many_deleted")
    if lost:
        stops.append("missing_columns")
    # 틀린 행이 표에 이미 있던 행인지는 알 수 없다. 그랬다면 보냈는데도 지워진다.
    if gone and wrong:
        stops.append("wrong_and_deleted")
    return stops


def _accepted(report: dict[str, Any], accepted: dict[str, Any] | None) -> bool:
    """멈출 까닭이 없거나, 사람이 그것을 보고 넣기로 했는가."""
    if not report["stops"]:
        return True
    return (
        accepted is not None
        and set(report["stops"]) <= set(accepted["stops"])
        and report["deleted"] <= accepted["deleted"]
        and report["changed"] <= accepted["changed"]
    )


async def _settle(
    conn: psycopg.AsyncConnection,
    told: Announcement,
    batch_id: int,
    status: str,
    report: dict[str, Any],
) -> dict[str, Any]:
    """결과를 적고 받은 행을 치운다."""
    for place in ("staged_row", "part"):
        await conn.execute(
            sql.SQL("DELETE FROM {} WHERE batch_id = %s").format(sql.Identifier("load", place)),
            [batch_id],
        )
    await conn.execute(
        """
        UPDATE load.batch SET status = %(status)s, report = %(report)s, plan = NULL,
            loaded_at = CASE WHEN %(loaded)s THEN now() END,
            load_order = CASE WHEN %(loaded)s THEN nextval('load.load_order') END,
            accepted = CASE WHEN %(loaded)s THEN accepted END
        WHERE batch_id = %(batch)s
        """,
        {
            "status": status,
            "report": Jsonb(report),
            "loaded": status == "loaded",
            "batch": batch_id,
        },
    )
    return await answer_for(
        conn,
        {
            "run_id": told.source.run_id,
            "piece_no": told.source.piece_no,
            "batch_id": batch_id,
            "status": status,
            "report": report,
        },
    )


async def refresh_counts(conn: psycopg.AsyncConnection, answers: Sequence[dict[str, Any]]) -> None:
    """많이 달라진 표의 줄 수를 다시 어림한다.

    DB가 스스로 하기도 하지만, 조각이 쉬지 않고 오면 표가 늘 잠겨 있어 하지 못한다.
    """
    batches = [answer["batch_id"] for answer in answers if answer.get("state") == "loaded"]
    cursor = await conn.execute(
        """
        SELECT t.name FROM catalog.table_entry t
        JOIN pg_stat_user_tables s ON s.schemaname = 'business' AND s.relname = t.name
        JOIN pg_class c ON c.oid = s.relid
        WHERE t.table_id IN (SELECT table_id FROM load.batch WHERE batch_id = ANY (%s))
          AND s.n_mod_since_analyze > 1000 + greatest(c.reltuples, 0) * 0.1
        """,
        [batches],
    )
    for (name,) in await cursor.fetchall():
        await conn.execute(
            sql.SQL("ANALYZE (SKIP_LOCKED) {}").format(sql.Identifier("business", name))
        )
