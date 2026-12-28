"""프로그램이 보낸 자료를 사람이 보고 확정한다."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Path, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field

from automaticdb.access import limits
from automaticdb.access.change import NO_NUL, Strict
from automaticdb.access.job import ConfirmFeeds
from automaticdb.access.permission import DATA_LOAD, SCHEMA_APPROVE
from automaticdb.loading.plan import FeedChoices
from automaticdb.loading.recommend import Known, recommend
from automaticdb.say import Say
from automaticdb.web.caller import LoggedIn, Person
from automaticdb.web.envelope import ApiError, success
from automaticdb.web.jobs import hand_over
from automaticdb.web.pieces import ANSWERED, MOVED, NOT_SEALABLE, UNANSWERED, Stop
from automaticdb.web.services import services
from automaticdb.web.staging import conflict, hold_run, take_back

router = APIRouter(prefix="/v1/feeds", tags=["프로그램 자료"])

_LISTED = 200
#: 수집을 묶어 보여 줄 때 살펴보는 조각의 수. 대장이 길어져도 목록이 느려지지 않게 한다.
_LOOKED = 5000

Id = Annotated[int, Path(ge=1, le=2**63 - 1)]


class Seen(Strict):
    """화면에서 보고 넣기로 한 결과. 그 사이에 달라졌으면 받지 않는다."""

    stops: Annotated[list[Stop], Field(max_length=10)]
    changed: Annotated[int, Field(ge=0)]
    deleted: Annotated[int, Field(ge=0)]
    #: 틀렸거나 겹쳐서 빼는 행.
    left_out: Annotated[int, Field(ge=0)]
    #: 새로 낼 때마다 달라지는 컬럼을 빼고 볼 때 없어지는 행.
    vanished: Annotated[int, Field(ge=0)] = 0
    #: 컬럼마다 잃는 값의 수.
    losing: Annotated[dict[str, int], Field(max_length=2000, default_factory=dict)]


class Run(Strict):
    service: Annotated[str, Field(max_length=63, pattern=NO_NUL)]
    run_id: Annotated[str, Field(max_length=100, pattern=NO_NUL)]


def _plain(row: dict[str, Any]) -> dict[str, Any]:
    return {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in row.items()
    }


@router.get("", summary="프로그램이 보낸 자료, 멈춘 조각, 최근의 수집")
async def list_feeds(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(DATA_LOAD)
    async with (
        services(request).loader.connection() as conn,
        conn.cursor(row_factory=dict_row) as cursor,
    ):
        await cursor.execute(
            """
            SELECT f.feed_id, f.service, f.dataset, f.target, a.name AS by, f.created_at,
                   t.name AS table, t.label AS table_label, t.hidden_at IS NOT NULL AS table_hidden,
                   f.mode, f.group_by, f.renewed, f.sent, f.confirmed_at,
                   f.proposal, asked_at AS proposed_at, last.loaded_at, d.told AS described,
                   -- 줄 수는 PostgreSQL이 어림해 둔 것이다. 세지 않은 표는 빈 값으로 준다.
                   (SELECT nullif(c.reltuples, -1)::bigint FROM pg_class c
                    WHERE c.oid = to_regclass('business.' || t.name)) AS approx_rows,
                   (SELECT coalesce(jsonb_object_agg(one.key, e.name), '{}')
                    FROM jsonb_each_text(f.columns) one
                    LEFT JOIN catalog.column_entry e
                        ON e.column_id = one.value::bigint AND e.hidden_at IS NULL) AS columns,
                   -- 숨긴 컬럼에 넣던 것. 되살리면 다시 들어간다.
                   (SELECT coalesce(jsonb_agg(one.key), '[]')
                    FROM jsonb_each_text(f.columns) one
                    JOIN catalog.column_entry e ON e.column_id = one.value::bigint
                    WHERE e.hidden_at IS NOT NULL) AS hidden,
                   -- 물어 둔 컬럼 가운데 표에 같은 이름이 이미 있는 것. 새로 더할 수 없다.
                   (SELECT coalesce(jsonb_agg(e.name), '[]')
                    FROM jsonb_array_elements(f.proposal -> 'columns') one
                    JOIN catalog.column_entry e
                        ON e.table_id = f.table_id AND e.name = one ->> 'name') AS existing
            FROM load.feed f JOIN access.account a USING (account_id)
            LEFT JOIN catalog.table_entry t USING (table_id)
            LEFT JOIN load.description d USING (service, dataset, target)
            LEFT JOIN load.asked USING (feed_id)
            LEFT JOIN LATERAL (
                SELECT max(b.loaded_at) AS loaded_at FROM load.batch b
                WHERE b.table_id = f.table_id AND b.feed_id = f.feed_id AND b.status = 'loaded'
            ) last ON true
            -- 물을 것이 있는 자료를 앞에 둔다.
            ORDER BY f.proposal IS NULL, f.service, f.dataset, f.target
            """
        )
        feeds = [_plain(row) for row in await cursor.fetchall()]
        await _fill_in(conn, feeds)
        await cursor.execute(
            f"""
            SELECT b.batch_id, b.feed_id, b.service, b.source_name AS dataset, b.run_id,
                   b.piece_no, b.slice, b.collected_at, b.created_at, b.report,
                   b.accepted IS NOT NULL AND NOT {MOVED} AS accepted, {ANSWERED} AS answered,
                   {UNANSWERED} AS numbers, {NOT_SEALABLE} AS not_sealable
            FROM load.batch b JOIN load.feed f USING (feed_id)
            WHERE b.status = 'waiting'
            ORDER BY b.batch_id DESC LIMIT %s
            """,
            [_LISTED],
        )
        waiting = [_plain(row) for row in await cursor.fetchall()]
        await cursor.execute(
            """
            SELECT service, run_id, array_agg(DISTINCT source_name) AS datasets,
                   min(collected_at) AS collected_at, max(loaded_at) AS loaded_at,
                   count(*) AS pieces,
                   count(*) FILTER (WHERE status = 'loaded') AS loaded,
                   count(*) FILTER (WHERE status = 'waiting') AS waiting,
                   count(*) FILTER (WHERE status = 'rolled_back') AS rolled_back,
                   sum((report ->> 'added')::bigint) FILTER (WHERE status = 'loaded')::bigint
                       AS added,
                   sum((report ->> 'changed')::bigint) FILTER (WHERE status = 'loaded')::bigint
                       AS changed,
                   sum((report ->> 'deleted')::bigint) FILTER (WHERE status = 'loaded')::bigint
                       AS deleted,
                   -- 묻지 않고 넣었어도 빠진 것이 있으면 사람이 알아야 한다.
                   sum((report ->> 'left_out')::bigint) FILTER (WHERE status = 'loaded')::bigint
                       AS left_out,
                   jsonb_agg(DISTINCT report -> 'missing_columns')
                       FILTER (WHERE status = 'loaded') AS missing,
                   array_agg(DISTINCT feed_id) AS feeds,
                   -- 조각마다의 번호, 상태, 행의 수.
                   jsonb_agg(jsonb_build_array(piece_no, status, report -> 'row_count')
                             ORDER BY piece_no) AS bars
            FROM (SELECT * FROM load.batch WHERE feed_id IS NOT NULL AND status <> 'open'
                  ORDER BY batch_id DESC LIMIT %s) b
            GROUP BY service, run_id ORDER BY max(batch_id) DESC LIMIT %s
            """,
            [_LOOKED, _LISTED],
        )
        runs = [_plain(row) for row in await cursor.fetchall()]
    return success(request.state.request_id, {"feeds": feeds, "waiting": waiting, "runs": runs})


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


@router.post(
    "/confirm",
    summary="자료들을 넣을 표와 컬럼을 확정한다. 하나라도 안 되면 모두 하지 않는다",
)
async def confirm(request: Request, person: LoggedIn, body: FeedChoices) -> JSONResponse:
    person.require(DATA_LOAD)
    person.require(SCHEMA_APPROVE)
    job = ConfirmFeeds(account_id=person.account_id, choices=body)
    made = await hand_over(services(request).state, job, limits.SCHEMA_WAIT)
    return success(request.state.request_id, made)


@router.post("/{feed_id}/dismiss", summary="물어 둔 것을 치운다. 다시 오면 다시 묻는다")
async def dismiss(request: Request, person: LoggedIn, feed_id: Id) -> JSONResponse:
    person.require(DATA_LOAD)
    person.require(SCHEMA_APPROVE)
    async with services(request).loader.connection() as conn:
        cursor = await conn.execute(
            "UPDATE load.feed SET proposal = NULL, proposed_at = NULL"
            " WHERE feed_id = %s AND proposal IS NOT NULL",
            [feed_id],
        )
        if not cursor.rowcount:
            raise conflict(
                Say("확인할 것이 없는 데이터입니다.", "There's nothing to confirm for this data."),
                Say("목록을 새로고침하세요.", "Reload the list."),
                "feed_id",
            )
    return success(request.state.request_id, {"feed_id": feed_id, "dismissed": True})


@router.post("/pieces/{batch_id}/accept", summary="멈춘 조각을 그래도 넣기로 한다")
async def accept(request: Request, person: LoggedIn, batch_id: Id, body: Seen) -> JSONResponse:
    person.require(DATA_LOAD)
    async with services(request).loader.connection() as conn, conn.transaction():
        cursor = await conn.execute(
            "SELECT report FROM load.batch WHERE batch_id = %s AND status = 'waiting' FOR UPDATE",
            [batch_id],
        )
        row = await cursor.fetchone()
        if row is None:
            raise _not_waiting()
        report = row[0]
        if "numbers_found" in report["stops"]:
            raise conflict(
                Say(
                    "주민등록번호 같은 신분 번호로 보이는 값이 있어 그대로 저장할 수 없습니다.",
                    "Some values look like ID numbers, so the data can't be saved as is.",
                ),
                Say(
                    "표 설정에서 그 컬럼의 번호 처리 방법을 선택하세요. 선택하고 나면 다음에 "
                    "보낼 때 저장됩니다.",
                    "Choose how to handle numbers for that column in Table settings. The data is "
                    "saved the next time it's sent.",
                ),
                "stops",
            )
        seen = body.model_dump(mode="json")
        # 앞선 판이 멈춘 조각에는 없는 것이 있다.
        shown = {name: report[name] for name in seen if name in report}
        if seen != {"vanished": 0, "losing": {}} | shown:
            raise conflict(
                Say("그사이에 결과가 바뀌었습니다.", "The results changed in the meantime."),
                Say("목록을 새로고침하고 다시 확인하세요.", "Reload the list and check again."),
                "stops",
            )
        seen = shown
        # 넣을 표를 다시 정하면, 앞의 표를 보고 넣기로 한 것은 쓰지 않는다.
        seen["confirmed_at"] = report.get("confirmed_at")
        await conn.execute(
            "UPDATE load.batch SET accepted = %s WHERE batch_id = %s", [Jsonb(seen), batch_id]
        )
    return success(request.state.request_id, {"batch_id": batch_id, "accepted": True})


@router.post("/pieces/{batch_id}/refuse", summary="멈춘 조각을 받지 않기로 한다")
async def refuse(request: Request, person: LoggedIn, batch_id: Id) -> JSONResponse:
    person.require(DATA_LOAD)
    async with services(request).loader.connection() as conn:
        cursor = await conn.execute(
            "UPDATE load.batch SET status = 'refused', accepted = NULL"
            " WHERE batch_id = %s AND status = 'waiting'",
            [batch_id],
        )
        if not cursor.rowcount:
            raise _not_waiting()
    return success(request.state.request_id, {"batch_id": batch_id, "status": "refused"})


def _not_waiting() -> ApiError:
    return conflict(
        Say("보류된 데이터가 아닙니다.", "This data isn't on hold."),
        Say("목록을 새로고침하세요.", "Reload the list."),
        "batch_id",
    )


@router.post(
    "/runs/rollback",
    summary="수집 하나로 넣은 것을 모두 되돌린다. 그 수집의 남은 조각도 받지 않는다",
)
async def roll_back_run(request: Request, person: LoggedIn, body: Run) -> JSONResponse:
    person.require(DATA_LOAD)
    async with services(request).loader.connection() as conn, conn.transaction():
        await hold_run(conn, body.service, body.run_id, undo=True)
        cursor = await conn.execute(
            """
            SELECT t.name, array_agg(b.batch_id) FROM (
                SELECT batch_id, table_id FROM load.batch
                WHERE service = %s AND run_id = %s AND status = 'loaded'
                ORDER BY batch_id FOR UPDATE
            ) b LEFT JOIN catalog.table_entry t USING (table_id)
            -- 여럿이 함께 되돌려도 서로 기다리지 않게 늘 같은 차례로 잠근다.
            GROUP BY t.table_id ORDER BY t.table_id
            """,
            [body.service, body.run_id],
        )
        tables = await cursor.fetchall()
        if not tables:
            raise conflict(
                Say("저장된 데이터가 없는 수집입니다.", "Nothing from this run is saved."),
                Say("목록을 새로고침하세요.", "Reload the list."),
                "run_id",
            )
        count = 0
        for name, batches in tables:
            count += len(batches)
            if name is not None:
                await take_back(conn, name, batches, person.account_id)
                continue
            # 행이 없던 조각이거나 표를 지웠다.
            await conn.execute(
                "UPDATE load.batch SET status = 'rolled_back', rolled_back_at = now(),"
                " rolled_back_by = %s WHERE batch_id = ANY (%s)",
                [person.account_id, batches],
            )
        await _close_run(conn, body, person)
    return success(request.state.request_id, {"run_id": body.run_id, "rolled_back": count})


async def _close_run(conn: psycopg.AsyncConnection, run: Run, person: Person) -> None:
    """아직 넣지 않은 조각과 뒤늦게 올 조각도 넣지 않는다."""
    cursor = await conn.execute(
        "UPDATE load.batch SET status = 'rolled_back', rolled_back_at = now(),"
        " rolled_back_by = %s, report = '{}', accepted = NULL, plan = NULL"
        " WHERE service = %s AND run_id = %s AND status IN ('open', 'waiting') RETURNING batch_id",
        [person.account_id, run.service, run.run_id],
    )
    closed = [row[0] for row in await cursor.fetchall()]
    await conn.execute("DELETE FROM load.part WHERE batch_id = ANY (%s)", [closed])
    await conn.execute(
        "INSERT INTO load.undone_run (service, run_id, undone_by) VALUES (%s, %s, %s)",
        [run.service, run.run_id, person.account_id],
    )
