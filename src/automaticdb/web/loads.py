"""사람이 올린 CSV를 넣는다.

차례가 있다. 파일을 읽어 본다, 어느 열을 어디에 넣을지 확정한다, 행을 받아 검사한다, 넣는다.
넣기 전까지는 업무 표에 닿지 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from automaticdb.access import limits
from automaticdb.access.job import CreateTable
from automaticdb.access.permission import DATA_LOAD, SCHEMA_APPROVE
from automaticdb.loading.csv_file import (
    CsvFile,
    Delimiter,
    Shape,
    UnusableFile,
    measure,
    open_csv,
)
from automaticdb.loading.inspect import inspect
from automaticdb.loading.naming import propose_name
from automaticdb.loading.numbers import WHOLE
from automaticdb.loading.plan import LoadPlan
from automaticdb.loading.rows import NumbersFound, Staged, Target, prepare_rows
from automaticdb.loading.sealing import BatchSeal
from automaticdb.web.caller import LoggedIn, Person
from automaticdb.web.envelope import ApiError, success
from automaticdb.web.jobs import hand_over
from automaticdb.web.load_sql import Column, LoadSql, Table, changed_since, read_table, undo
from automaticdb.web.services import services

router = APIRouter(prefix="/v1/loads", tags=["적재"])

#: 한 번에 받는 파일의 크기.
MOST_BYTES = 50 * 1024 * 1024
#: 틀린 행이나 밀린 행이 이만큼을 넘으면 사람에게 다시 묻는다.
_WRONG_SHARE = 0.05
#: 통째로 바꿀 때 지워지는 행이 이만큼을 넘으면 사람에게 다시 묻는다.
_GONE_SHARE = 0.2
_REJECTED_SHOWN = 1000
_LISTED = 200

Stop = Literal[
    "too_many_wrong",
    "too_many_superseded",
    "too_many_deleted",
    "wrong_and_deleted",
    "missing_columns",
]

#: 큰 파일을 여럿이 함께 읽으면 메모리가 모자랄 수 있다. 워커마다 하나씩 읽는다.
_one_file = asyncio.Semaphore(1)

BatchId = Annotated[int, Field(ge=1, le=2**63 - 1)]


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    #: 알고도 넣기로 한 것.
    accept: Annotated[list[Stop], Field(max_length=5)] = []


def _conflict(message: str, what_to_do: str, where: str | None = None) -> ApiError:
    return ApiError("conflict", message, where=where, what_to_do=what_to_do, retry="after_fix")


def _invalid(message: str, what_to_do: str, where: str | None = None) -> ApiError:
    return ApiError(
        "invalid_request", message, where=where, what_to_do=what_to_do, retry="after_fix"
    )


async def _read_body(request: Request) -> bytes:
    too_large = ApiError(
        "too_large",
        f"한 번에 {MOST_BYTES // 1024 // 1024}MB까지 받습니다.",
        where=None,
        what_to_do="파일을 나누어 올리세요. 나눈 파일마다 제목 줄이 있어야 합니다.",
        retry="after_fix",
    )
    body = bytearray()
    received = 0
    async for part in request.stream():
        received += len(part)
        if received <= MOST_BYTES:
            body += part
            continue
        # 보내는 중에 끊으면 까닭이 전해지지 않는다. 조금 넘은 것은 버리며 끝까지 받는다.
        body.clear()
        if received > MOST_BYTES * 2:
            raise too_large
    if received > MOST_BYTES:
        raise too_large
    return bytes(body)


def _unusable(error: UnusableFile) -> ApiError:
    return _invalid(error.message, error.what_to_do, "file")


@router.post(
    "/inspect",
    summary="CSV를 읽어 보고 넣을 곳을 권한다. 아무것도 저장하지 않는다",
    openapi_extra={"requestBody": {"content": {"text/csv": {}}, "required": True}},
)
async def inspect_file(
    request: Request,
    person: LoggedIn,
    name: Annotated[str, Query(max_length=200)] = "",
    table: Annotated[str | None, Query(max_length=63)] = None,
    delimiter: Delimiter | None = None,
    drop_empty_tail: bool = False,
    fill_short: bool = False,
) -> JSONResponse:
    person.require(DATA_LOAD)

    def look(body: bytes) -> dict[str, Any]:
        file = open_csv(body, delimiter)
        return inspect(file, drop_empty_tail=drop_empty_tail, fill_short=fill_short)

    async with _one_file:
        body = await _read_body(request)
        try:
            found = await asyncio.to_thread(look, body)
        except UnusableFile as error:
            raise _unusable(error) from error
        digest = hashlib.sha256(body).digest()
        del body
    async with services(request).loader.connection() as conn:
        target = await read_table(conn, table) if table is not None else None
        if table is not None and target is None:
            raise _no_table("table")
        await _propose(conn, found, target, name)
        loaded = await _find_loaded(conn, target.table_id, digest) if target else None
    return success(
        request.state.request_id,
        {**found, "sha256": digest.hex(), "table": table, "loaded_batch_id": loaded},
    )


def _no_table(where: str) -> ApiError:
    return ApiError(
        "table_not_available",
        "그런 표가 없습니다.",
        where=where,
        what_to_do="GET /v1/tables 로 쓸 수 있는 표를 확인하세요.",
        retry="after_fix",
    )


async def _propose(
    conn: psycopg.AsyncConnection, found: dict[str, Any], target: Table | None, name: str
) -> None:
    """열마다 넣을 컬럼이나 새 이름을, 새 표이면 이름과 비슷한 표를 권한다."""
    columns = found["columns"]
    taken: set[str] = set() if target is None else {c.name for c in target.columns}
    for column in columns:
        column["name"] = propose_name(column["title"], taken, f"column_{column['index'] + 1}")
        taken.add(column["name"])
    places = _places([column["title"] for column in columns])
    for column, (title, nth, _) in zip(columns, places, strict=True):
        column["label"] = _label(f"{title} {nth}" if title and nth > 1 else title)
    if target is not None:
        before = await _titles_before(conn, target.table_id)
        labels = Counter(c.label for c in target.columns)
        known = {c.name: c.name for c in target.columns}
        known |= {c.label: c.name for c in target.columns if labels[c.label] == 1}
        free = {c.name for c in target.columns if not c.generated}
        for column, place in zip(columns, places, strict=True):
            title, _, of = place
            # 제목이 겹치면 이름만으로는 어느 것인지 알 수 없다.
            chosen = before[place] if place in before else known.get(title) if of == 1 else None
            column["column"] = chosen if chosen in free else None
            # 전에 넣지 않기로 한 열이면 다시 묻지 않아도 된다.
            column["skipped_before"] = place in before and before[place] is None
            free.discard(chosen or "")
        return
    names = await conn.execute("SELECT name FROM catalog.table_entry")
    used = {row[0] for row in await names.fetchall()}
    stem = name.rsplit(".", 1)[0]
    found["new_table"] = {"name": propose_name(stem, used, "table_1"), "label": _label(stem)}
    titles = [column["title"] for column in columns if column["title"]]
    cursor = await conn.execute(
        """
        SELECT t.name, t.label, count(*)
        FROM catalog.table_entry t JOIN catalog.column_entry e USING (table_id)
        WHERE t.hidden_at IS NULL AND e.hidden_at IS NULL
          AND (e.label = ANY (%s) OR e.name = ANY (%s))
          AND EXISTS (SELECT 1 FROM load.batch b WHERE b.table_id = t.table_id)
        GROUP BY t.table_id HAVING count(*) * 2 > %s ORDER BY count(*) DESC, t.name LIMIT 3
        """,
        [titles, titles, len(titles)],
    )
    found["similar_tables"] = [
        {"name": row[0], "label": row[1], "same_columns": row[2]} for row in await cursor.fetchall()
    ]


def _label(text: str) -> str:
    """권하는 이름. 긴 제목은 이름이 받는 길이로 자른다."""
    return text[:60].strip()


#: 제목, 같은 제목 가운데 몇 번째인가, 같은 제목이 모두 몇인가.
_Place = tuple[str, int, int]


def _places(titles: list[str]) -> list[_Place]:
    of = Counter(titles)
    seen: Counter[str] = Counter()
    places = []
    for title in titles:
        seen[title] += 1
        places.append((title, seen[title], of[title]))
    return places


async def _titles_before(conn: psycopg.AsyncConnection, table_id: int) -> dict[_Place, str | None]:
    """전에 넣은 파일의 열마다, 넣은 컬럼의 지금 이름. 넣지 않은 열은 비어 있다."""
    cursor = await conn.execute(
        """
        SELECT DISTINCT ON (one ->> 0, one -> 1, one -> 2)
               one ->> 0, (one ->> 1)::int, (one ->> 2)::int, one ->> 3 IS NULL, e.name
        FROM load.batch b CROSS JOIN jsonb_array_elements(b.titles) one
        LEFT JOIN catalog.column_entry e
            ON e.column_id = (one ->> 3)::bigint AND e.hidden_at IS NULL
        WHERE b.table_id = %s AND b.status = 'loaded'
        ORDER BY one ->> 0, one -> 1, one -> 2, b.load_order DESC
        """,
        [table_id],
    )
    return {
        (title, nth, of): name
        for title, nth, of, skipped, name in await cursor.fetchall()
        # 넣은 컬럼이 숨겨졌거나 지워졌으면 모르는 제목으로 본다.
        if skipped or name is not None
    }


async def _find_loaded(conn: psycopg.AsyncConnection, table_id: int, digest: bytes) -> int | None:
    cursor = await conn.execute(
        "SELECT batch_id FROM load.batch"
        " WHERE table_id = %s AND source_sha256 = %s AND status = 'loaded'",
        [table_id, digest],
    )
    row = await cursor.fetchone()
    return row[0] if row else None


def _already(batch_id: int) -> ApiError:
    return _conflict(
        f"같은 파일이 이미 들어 있습니다({batch_id}번).",
        "다시 넣으려면 그 묶음을 먼저 되돌리세요.",
    )


@router.post("", summary="어느 열을 어디에 넣을지 확정한다")
async def open_load(request: Request, person: LoggedIn, body: LoadPlan) -> JSONResponse:
    person.require(DATA_LOAD)
    if body.new_table is not None:
        person.require(SCHEMA_APPROVE)
    digest = bytes.fromhex(body.source.sha256)
    async with services(request).loader.connection() as conn:
        table = await _find_target(conn, body)
        filled = _fill(body, table)
        if table.table_id:
            loaded = await _find_loaded(conn, table.table_id, digest)
            if loaded is not None:
                raise _already(loaded)
        if any(_seals(column) for column in filled):
            await _usable_key(conn)
        cursor = await conn.execute(
            """
            INSERT INTO load.batch
                (account_id, table_id, table_name, source_name, source_sha256, mode, plan)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING batch_id
            """,
            [
                person.account_id,
                table.table_id or None,
                table.name,
                body.source.name,
                digest,
                body.mode,
                Jsonb(body.model_dump(mode="json")),
            ],
        )
        made = await cursor.fetchone()
    return success(
        request.state.request_id,
        {
            "batch_id": made[0] if made else None,
            "missing_columns": _missing(table, filled),
        },
    )


def _seals(column: Column) -> bool:
    return column.replacement in WHOLE or column.replacement == "inside"


async def _usable_key(conn: psycopg.AsyncConnection) -> tuple[str, bytes]:
    """번호를 잠글 열쇠. 여는 쪽을 잃어버렸으면 다시 열 수 없는 값을 새로 만들지 않는다."""
    cursor = await conn.execute(
        "SELECT key_id, public_key, available FROM load.number_key ORDER BY created_at DESC LIMIT 1"
    )
    row = await cursor.fetchone()
    if row is None or not row[2]:
        raise _conflict(
            "번호를 잠그는 열쇠가 이 PC에 없습니다.",
            "서버 PC에서 `automaticdb number-key --restore`로 적어 둔 열쇠를 되살리세요.",
        )
    return row[0], row[1]


async def _find_target(
    conn: psycopg.AsyncConnection, plan: LoadPlan, *, made: bool = False
) -> Table:
    """넣을 표. 새 표이고 아직 만들지 않았으면 확정한 모양으로 본다."""
    found = await read_table(conn, plan.table)
    if plan.new_table is None or made:
        if found is None:
            raise _no_table("table")
        if not found.loadable:
            raise _invalid(
                "파일을 넣을 수 없는 표입니다.", "올린 파일로 만든 표를 고르세요.", "table"
            )
        return found
    cursor = await conn.execute("SELECT 1 FROM catalog.table_entry WHERE name = %s", [plan.table])
    if await cursor.fetchone() is not None:
        raise _conflict(
            "같은 이름의 표가 이미 있습니다. 숨긴 표일 수도 있습니다.",
            "다른 이름을 쓰거나 그 표에 넣으세요.",
            "new_table.name",
        )
    columns = tuple(
        Column(
            column_id=0,
            name=c.name,
            label=c.label,
            type=c.type,
            is_key=c.is_key,
            required=c.is_key or c.required,
            generated=False,
            replacement=c.replacement,
            parent=None,
        )
        for c in plan.new_table.columns
    )
    return Table(0, plan.table, plan.new_table.label, columns, loadable=True)


def _fill(plan: LoadPlan, table: Table) -> list[Column]:
    """파일의 열을 넣을 컬럼. 대기 표의 칸도 이 차례다."""
    known = {c.name: c for c in table.columns if not c.generated}
    filled = []
    for i, chosen in enumerate(plan.columns):
        if chosen.column is None:
            continue
        if chosen.column not in known:
            raise ApiError(
                "column_not_available",
                "넣을 수 없는 컬럼이 있습니다.",
                where=f"columns[{i}].column",
                what_to_do=f"GET /v1/tables/{table.name} 로 쓸 수 있는 컬럼을 확인하세요.",
                retry="after_fix",
            )
        filled.append(known[chosen.column])
    absent = [c.label for c in known.values() if c.required and c not in filled]
    if absent:
        raise _invalid(
            "비면 안 되는 컬럼에 넣을 열이 없습니다: " + ", ".join(absent[:5]),
            "그 컬럼에 넣을 파일의 열을 고르세요.",
            "columns",
        )
    if plan.mode == "upsert" and not any(c.is_key for c in filled):
        raise _invalid(
            "줄을 구분하는 키가 없는 표에는 덮어쓸 수 없습니다.",
            "더하기나 통째로 바꾸기를 고르세요.",
            "mode",
        )
    return filled


def _missing(table: Table, filled: list[Column]) -> list[str]:
    """이 파일에 없는 컬럼. 이미 있는 행은 앞 값을 그대로 둔다."""
    return [c.name for c in table.columns if not c.generated and c not in filled]


async def _read_batch(
    conn: psycopg.AsyncConnection, batch_id: int, person: Person, *, own: bool
) -> dict[str, Any]:
    cursor = await conn.cursor(row_factory=dict_row).execute(
        """
        SELECT b.batch_id, b.account_id, a.name AS by, b.table_id,
               coalesce(t.name, b.table_name) AS table, t.label AS table_label,
               b.source_name, b.source_sha256 AS sha256, b.mode, b.plan, b.checked_as,
               b.status, b.report,
               b.created_at, b.loaded_at, b.rolled_back_at
        FROM load.batch b JOIN access.account a USING (account_id)
        LEFT JOIN catalog.table_entry t USING (table_id)
        WHERE b.batch_id = %s AND (NOT %s OR b.account_id = %s)
        FOR UPDATE OF b
        """,
        [batch_id, own, person.account_id],
    )
    row = await cursor.fetchone()
    if row is None:
        raise ApiError(
            "not_found",
            "그런 적재가 없습니다.",
            where="batch_id",
            what_to_do="GET /v1/loads 로 번호를 확인하세요. 하루가 지난 것은 지워집니다.",
            retry="after_fix",
        )
    return row


def _targets(plan: LoadPlan, filled: list[Column], shape: Shape) -> list[Target]:
    chosen = {c.index: c for c in plan.columns}
    unanswered = [
        i
        for i, title in enumerate(shape.titles)
        if i not in chosen and (title or i in shape.untitled)
    ]
    wrong = [i for i in chosen if i >= len(shape.titles) or chosen[i].title != shape.titles[i]]
    if unanswered or wrong:
        raise _invalid(
            f"파일의 {(unanswered or wrong)[0] + 1}번째 열이 확정한 것과 맞지 않습니다.",
            "파일을 다시 읽고 열마다 넣을 곳을 고르세요.",
            "file",
        )
    by_name = {c.name: c for c in filled}
    return [
        Target(c.index, c.title, k.name, k.type, k.is_key, k.required, k.replacement)
        for c in plan.columns
        if c.column is not None
        for k in [by_name[c.column]]
    ]


@router.put(
    "/{batch_id}/rows",
    summary="확정한 파일을 보내 검사한다. 업무 표에는 아직 넣지 않는다",
    openapi_extra={"requestBody": {"content": {"text/csv": {}}, "required": True}},
)
async def send_rows(request: Request, person: LoggedIn, batch_id: BatchId) -> JSONResponse:
    person.require(DATA_LOAD)
    tools = services(request)
    async with _one_file:
        body = await _read_body(request)
        digest = hashlib.sha256(body).digest()
        async with tools.loader.connection() as conn, conn.transaction():
            batch = await _read_batch(conn, batch_id, person, own=True)
            if batch["status"] not in ("open", "staged"):
                raise _finished(batch)
            if digest != batch["sha256"]:
                raise _conflict(
                    "확정한 파일과 내용이 다릅니다.", "파일을 다시 읽는 것부터 하세요.", "file"
                )
            plan = LoadPlan.model_validate(batch["plan"])
            table = await _find_target(conn, plan, made=batch["table_id"] is not None)
            filled = _fill(plan, table)
            try:
                file, shape = await asyncio.to_thread(_open, body, plan)
                del body
                targets = _targets(plan, filled, shape)
                seal = None
                if any(_seals(column) for column in filled):
                    key_id, public = await _usable_key(conn)
                    seal = BatchSeal(public)
                    await conn.execute("DELETE FROM load.batch_key WHERE batch_id = %s", [batch_id])
                    await conn.execute(
                        "INSERT INTO load.batch_key VALUES (%s, %s, %s)",
                        [batch_id, key_id, seal.wrapped],
                    )
                await _stage(conn, batch_id, prepare_rows(file, shape, plan.reading, targets, seal))
            except UnusableFile as error:
                raise _unusable(error) from error
            except NumbersFound as found:
                raise _conflict(
                    f"'{found.target.title}' 열의 {found.line}번째 줄에 주민등록번호나 카드번호 "
                    "같은 모양이 있습니다.",
                    "그 컬럼의 번호를 어떻게 할지 먼저 고르세요.",
                    found.target.name,
                ) from found
            report = await _examine(conn, batch_id, plan, table, filled, rows_read=shape.rows)
            report["blank_lines"] = file.blank_lines
            await conn.execute(
                "UPDATE load.batch SET status = 'staged', report = %s, checked_as = %s"
                " WHERE batch_id = %s",
                [Jsonb(report), Jsonb(_as_checked(filled)), batch_id],
            )
    return success(request.state.request_id, {"batch_id": batch_id, "report": report})


def _as_checked(filled: list[Column]) -> list[list[Any]]:
    """대기 표의 값을 만들 때 쓴 규칙. 번호를 어떻게 가렸는지와 어느 타입으로 봤는지."""
    return [[c.column_id, c.name, c.type, c.replacement, c.is_key, c.required] for c in filled]


def _still_as_checked(filled: list[Column], before: list[list[Any]]) -> bool:
    now = _as_checked(filled)
    if all(column_id == 0 for column_id, *_ in before):
        # 새 표는 검사할 때 아직 없어 컬럼의 번호가 없다.
        now = [[0, *rest] for _, *rest in now]
    return now == before


def _open(body: bytes, plan: LoadPlan) -> tuple[CsvFile, Shape]:
    file = open_csv(body, plan.reading.delimiter)
    return file, measure(file)


def _finished(batch: dict[str, Any]) -> ApiError:
    return _conflict(
        "이미 되돌린 적재입니다." if batch["status"] == "rolled_back" else "이미 끝난 적재입니다.",
        "다시 넣으려면 파일을 읽는 것부터 하세요.",
    )


async def _stage(
    conn: psycopg.AsyncConnection, batch_id: int, chunks: Iterator[list[Staged]]
) -> None:
    await conn.execute("DELETE FROM load.staged_row WHERE batch_id = %s", [batch_id])
    await conn.execute("DELETE FROM load.rejected_row WHERE batch_id = %s", [batch_id])
    async with (
        conn.cursor() as cursor,
        cursor.copy(
            "COPY load.staged_row (batch_id, line, cells, sealed, error, error_column) FROM STDIN"
        ) as copy,
    ):
        while (chunk := await asyncio.to_thread(next, chunks, None)) is not None:
            for row in chunk:
                await copy.write_row((batch_id, *row))
    # 견줄 때 쓸 방법을 고르게 한다. 다른 큰 파일도 검사하는 중이면 기다리지 않고 넘어간다.
    await conn.execute("ANALYZE (SKIP_LOCKED) load.staged_row")


async def _count(conn: psycopg.AsyncConnection, statement: sql.Composed) -> tuple[int, ...]:
    row = await (await conn.execute(statement)).fetchone()
    return tuple(row or ())


async def _pointing_to(conn: psycopg.AsyncConnection, table_id: int) -> list[tuple[str, str, str]]:
    """이 표의 컬럼을 가리키는 다른 표의 컬럼. (가리키는 표, 가리키는 컬럼, 가리켜진 컬럼)."""
    cursor = await conn.execute(
        """
        SELECT ft.name, fc.name, tc.name
        FROM catalog.relation r
        JOIN catalog.column_entry fc ON fc.column_id = r.from_column
        JOIN catalog.table_entry ft ON ft.table_id = fc.table_id
        JOIN catalog.column_entry tc ON tc.column_id = r.to_column
        WHERE tc.table_id = %s
        ORDER BY ft.name, fc.name
        """,
        [table_id],
    )
    return [(row[0], row[1], row[2]) for row in await cursor.fetchall()]


async def _examine(
    conn: psycopg.AsyncConnection,
    batch_id: int,
    plan: LoadPlan,
    table: Table,
    filled: list[Column],
    *,
    rows_read: int,
    same_twice: int = 0,
) -> dict[str, Any]:
    """틀린 행을 빼고, 넣으면 무엇이 달라지는지 센다."""
    steps = LoadSql(table, filled, batch_id)
    for statement in steps.orphans():
        await conn.execute(statement)
    if any(c.is_key for c in filled):
        if plan.mode == "append":
            # 새 표는 아직 없다. 파일 안에서 겹친 것만 본다.
            for statement in steps.repeated_in_append()[: 2 if table.table_id else 1]:
                await conn.execute(statement)
        else:
            same_twice += (await conn.execute(steps.same_twice())).rowcount
            await conn.execute(steps.superseded())
    await conn.execute(
        "INSERT INTO load.rejected_row (batch_id, line, error, column_name)"
        " SELECT batch_id, line, error, error_column FROM load.staged_row"
        " WHERE batch_id = %s AND error IS NOT NULL",
        [batch_id],
    )
    await conn.execute(
        "DELETE FROM load.staged_row WHERE batch_id = %s AND error IS NOT NULL", [batch_id]
    )
    cursor = await conn.execute(
        "SELECT error, count(*) FROM load.rejected_row WHERE batch_id = %s GROUP BY error",
        [batch_id],
    )
    rejected: dict[str, int] = dict(await cursor.fetchall())
    superseded = rejected.pop("superseded", 0)
    added = changed = same = gone = there = 0
    if table.table_id:
        added, changed, same = await _count(conn, steps.compare())
        gone, there = await _count(conn, steps.count_gone())
    else:
        staged = sql.SQL("SELECT count(*) FROM load.staged_row WHERE batch_id = {}")
        (added,) = await _count(conn, staged.format(sql.Literal(batch_id)))
    missing = _missing(table, filled)
    linked = 0
    if plan.mode == "replace" and gone and table.table_id:
        links = await _pointing_to(conn, table.table_id)
        if links:
            linked = (await _count(conn, steps.count_linked(links)))[0]
    stops: list[Stop] = []
    if sum(rejected.values()) > rows_read * _WRONG_SHARE:
        stops.append("too_many_wrong")
    if superseded > rows_read * _WRONG_SHARE:
        stops.append("too_many_superseded")
    if plan.mode == "replace" and gone > there * _GONE_SHARE:
        stops.append("too_many_deleted")
    # 틀린 행이 표에 이미 있던 행인지는 알 수 없다. 그랬다면 파일에 있는데도 지워진다.
    if plan.mode == "replace" and gone and rejected:
        stops.append("wrong_and_deleted")
    if plan.mode == "replace" and missing and there:
        stops.append("missing_columns")
    return {
        "rows_read": rows_read,
        "rejected": rejected,
        "superseded": superseded,
        "same_twice": same_twice,
        "added": added,
        "changed": changed,
        "unchanged": same,
        "deleted": gone if plan.mode == "replace" else 0,
        "linked": linked,
        "missing_columns": missing,
        # 원래 값은 견줄 수 없어, 가린 컬럼은 늘 새 파일의 것으로 바꾼다.
        "sealed_columns": [c.name for c in filled if _seals(c)],
        "stops": stops,
    }


@router.post("/{batch_id}/finish", summary="검사한 행을 업무 표에 넣는다")
async def finish(
    request: Request, person: LoggedIn, batch_id: BatchId, body: Acceptance
) -> JSONResponse:
    person.require(DATA_LOAD)
    tools = services(request)
    async with tools.loader.connection() as conn:
        batch = await _read_batch(conn, batch_id, person, own=True)
        plan = LoadPlan.model_validate(batch["plan"])
        if batch["status"] == "staged":
            _accepted(batch["report"]["stops"], body.accept)
    if batch["status"] == "staged" and plan.new_table is not None and not batch["table_id"]:
        person.require(SCHEMA_APPROVE)
        made = await hand_over(
            tools.state,
            CreateTable(account_id=person.account_id, batch_id=batch_id, table=plan.new_table),
            limits.SCHEMA_WAIT,
        )
        async with tools.loader.connection() as conn:
            await conn.execute(
                "UPDATE load.batch SET table_id = %s WHERE batch_id = %s",
                [made["table_id"], batch_id],
            )
    try:
        async with tools.loader.connection() as conn, conn.transaction():
            report, table = await _load(conn, batch_id, person, body.accept)
    except psycopg.errors.LockNotAvailable as error:
        raise _busy() from error
    except psycopg.errors.UniqueViolation as error:
        # 같은 파일을 두 곳에서 함께 넣으면 하나만 들어간다.
        raise _conflict(
            "같은 파일이 방금 다른 곳에서 들어갔습니다.", "적재 기록을 확인하세요."
        ) from error
    except psycopg.errors.ProgramLimitExceeded as error:
        raise _invalid(
            "DB의 한 행이나 키가 담을 수 있는 크기를 넘는 행이 있습니다.",
            "열을 나누어 두 표에 넣거나, 키로 쓰는 값을 줄이세요.",
        ) from error
    if table is not None:
        async with tools.loader.connection() as conn:
            await conn.execute(sql.SQL("ANALYZE {}").format(table.place))
    return success(request.state.request_id, {"batch_id": batch_id, "report": report})


def _busy() -> ApiError:
    return ApiError(
        "unavailable",
        "다른 일이 이 표를 쓰고 있습니다.",
        where=None,
        what_to_do="잠시 뒤에 다시 하세요.",
        retry="later",
    )


def _accepted(stops: list[Stop], accept: list[Stop]) -> None:
    left = [stop for stop in stops if stop not in accept]
    if left:
        raise ApiError(
            "needs_confirmation",
            "확인하지 않은 것이 있어 넣지 않았습니다: " + ", ".join(left),
            where="accept",
            what_to_do="검사한 결과를 보고, 그래도 넣으려면 accept에 적으세요.",
            retry="after_fix",
        )


async def _load(
    conn: psycopg.AsyncConnection, batch_id: int, person: Person, accept: list[Stop]
) -> tuple[dict[str, Any], Table | None]:
    batch = await _read_batch(conn, batch_id, person, own=True)
    if batch["status"] == "loaded":
        # 답이 끊겨 다시 부른 것이다. 처음의 답을 돌려준다.
        return batch["report"], None
    if batch["status"] == "rolled_back":
        raise _finished(batch)
    before = batch["report"]
    if batch["status"] == "open" or await _lost_rows(conn, batch_id, before):
        raise _conflict("검사한 행이 없습니다.", "파일을 다시 보내세요.")
    plan = LoadPlan.model_validate(batch["plan"])
    table = await _hold_table(conn, batch["table"], "table")
    filled = _fill(plan, table)
    if not _still_as_checked(filled, batch["checked_as"]):
        raise _conflict("검사한 뒤에 컬럼의 설정이 바뀌었습니다.", _CHECK_AGAIN)
    steps = LoadSql(table, filled, batch_id)
    loaded = await _find_loaded(conn, table.table_id, batch["sha256"])
    if loaded is not None:
        raise _already(loaded)
    # 검사한 뒤에 표가 달라졌을 수 있다.
    report = await _examine(
        conn,
        batch_id,
        plan,
        table,
        filled,
        rows_read=before["rows_read"],
        same_twice=before["same_twice"],
    )
    report["blank_lines"] = before["blank_lines"]
    if any(report[count] > before[count] for count in ("deleted", "changed")):
        raise _conflict("검사한 뒤에 표가 달라져, 바꾸거나 지우는 행이 늘었습니다.", _CHECK_AGAIN)
    _accepted(report["stops"], accept)
    if not report["added"] + report["changed"] + report["unchanged"]:
        raise _invalid("넣을 행이 없습니다.", "틀린 행을 고쳐서 다시 올리세요.")
    if plan.mode == "replace":
        for statement in steps.delete_gone():
            await conn.execute(statement)
    if any(c.is_key for c in filled):
        for statement in steps.update_changed():
            await conn.execute(statement)
    await conn.execute(steps.insert_new())
    for statement in steps.store_sealed():
        await conn.execute(statement)
    await conn.execute("DELETE FROM load.staged_row WHERE batch_id = %s", [batch_id])
    await conn.execute(
        "UPDATE load.batch SET status = 'loaded', loaded_at = now(),"
        " load_order = nextval('load.load_order'), report = %s, titles = %s WHERE batch_id = %s",
        [Jsonb(report), Jsonb(_titles(plan, filled)), batch_id],
    )
    return report, table


_CHECK_AGAIN = "다시 검사해서 결과를 보고 넣으세요."


async def _hold_table(conn: psycopg.AsyncConnection, name: str, where: str) -> Table:
    """표를 잠그고 읽는다. 잠그는 사이에 컬럼의 설정이 바뀌었을 수 있어 잠근 뒤에 다시 읽는다."""
    table = await read_table(conn, name)
    if table is not None:
        await conn.execute(LoadSql(table, [], 0).lock())
        table = await read_table(conn, name)
    if table is None:
        raise _no_table(where)
    return table


def _titles(plan: LoadPlan, filled: list[Column]) -> list[tuple[str, int, int, int | None]]:
    ids = {c.name: c.column_id for c in filled}
    columns = sorted(plan.columns, key=lambda c: c.index)
    return [
        (*place, ids[c.column] if c.column else None)
        for c, place in zip(columns, _places([c.title for c in columns]), strict=True)
        if c.title
    ]


async def _lost_rows(conn: psycopg.AsyncConnection, batch_id: int, report: dict[str, Any]) -> bool:
    """대기 표는 서버가 갑자기 꺼지면 빈다."""
    expected: int = report["added"] + report["changed"] + report["unchanged"]
    statement = sql.SQL("SELECT count(*) FROM load.staged_row WHERE batch_id = {}")
    (count,) = await _count(conn, statement.format(sql.Literal(batch_id)))
    return count != expected


@router.post("/{batch_id}/rollback", summary="넣은 것을 되돌린다")
async def roll_back(request: Request, person: LoggedIn, batch_id: BatchId) -> JSONResponse:
    person.require(DATA_LOAD)
    changed = _conflict(
        "그 뒤에 표의 모양이나 행이 바뀌어 되돌릴 수 없습니다.",
        "뒤에 한 것을 먼저 되돌리세요.",
    )
    try:
        async with services(request).loader.connection() as conn, conn.transaction():
            batch = await _read_batch(conn, batch_id, person, own=False)
            if batch["status"] != "loaded":
                raise _conflict("들어 있는 적재가 아닙니다.", "적재 기록을 다시 여세요.")
            table = await _hold_table(conn, batch["table"], "batch_id")
            later = await changed_since(conn, table, batch_id)
            if later is not None:
                raise _conflict(
                    f"뒤에 들어온 {later}번이 같은 행을 바꾸거나 그대로 두었습니다.",
                    "뒤의 것부터 되돌리세요.",
                )
            for statement in undo(table, batch_id):
                await conn.execute(statement)
            await conn.execute(
                "UPDATE load.batch SET status = 'rolled_back', rolled_back_at = now(),"
                " rolled_back_by = %s WHERE batch_id = %s",
                [person.account_id, batch_id],
            )
    except psycopg.errors.LockNotAvailable as error:
        raise _busy() from error
    except (psycopg.IntegrityError, psycopg.DataError) as error:
        raise changed from error
    return success(request.state.request_id, {"batch_id": batch_id, "status": "rolled_back"})


#: 적재 하나에서 화면에 보여 줄 것.
_SHOWN = (
    "batch_id",
    "by",
    "table",
    "table_label",
    "source_name",
    "mode",
    "status",
    "report",
    "created_at",
    "loaded_at",
    "rolled_back_at",
)


def _summary(batch: dict[str, Any]) -> dict[str, Any]:
    return {
        name: batch[name].isoformat() if isinstance(batch[name], datetime) else batch[name]
        for name in _SHOWN
    }


@router.get("", summary="적재 기록")
async def list_loads(
    request: Request,
    person: LoggedIn,
    table: Annotated[str | None, Query(max_length=63)] = None,
) -> JSONResponse:
    person.require(DATA_LOAD)
    async with services(request).loader.connection() as conn:
        cursor = await conn.cursor(row_factory=dict_row).execute(
            """
            SELECT b.batch_id, a.name AS by, coalesce(t.name, b.table_name) AS table,
                   t.label AS table_label, b.source_name,
                   b.mode, b.status, b.report, b.created_at, b.loaded_at, b.rolled_back_at
            FROM load.batch b JOIN access.account a USING (account_id)
            LEFT JOIN catalog.table_entry t USING (table_id)
            WHERE b.status IN ('loaded', 'rolled_back') AND (%s::text IS NULL OR t.name = %s)
            ORDER BY b.batch_id DESC LIMIT %s
            """,
            [table, table, _LISTED],
        )
        rows = [_summary(row) for row in await cursor.fetchall()]
    return success(request.state.request_id, {"loads": rows})


@router.get("/{batch_id}", summary="적재 하나와 넣지 않은 행의 줄 번호")
async def read_load(request: Request, person: LoggedIn, batch_id: BatchId) -> JSONResponse:
    person.require(DATA_LOAD)
    async with services(request).loader.connection() as conn:
        batch = await _read_batch(conn, batch_id, person, own=False)
        cursor = await conn.execute(
            "SELECT line, error, column_name FROM load.rejected_row WHERE batch_id = %s"
            " ORDER BY line LIMIT %s",
            [batch_id, _REJECTED_SHOWN],
        )
        rejected = [
            {"line": line, "error": error, "column": column}
            for line, error, column in await cursor.fetchall()
        ]
    return success(request.state.request_id, {**_summary(batch), "rejected_rows": rejected})
