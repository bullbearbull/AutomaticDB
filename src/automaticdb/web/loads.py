"""사람이 올린 CSV를 넣는다.

차례가 있다. 파일을 읽어 본다, 어느 열을 어디에 넣을지 확정한다, 행을 받아 검사한다, 넣는다.
넣기 전까지는 업무 표에 닿지 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import Counter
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
from automaticdb.loading.plan import LoadPlan
from automaticdb.loading.rows import NumbersFound, Target, prepare_rows
from automaticdb.say import Say
from automaticdb.web.caller import LoggedIn, Person
from automaticdb.web.envelope import ApiError, success
from automaticdb.web.jobs import hand_over
from automaticdb.web.load_sql import Column, LoadSql, Table, read_table
from automaticdb.web.services import services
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
    no_table,
    put,
    read_body,
    read_counts,
    seals,
    set_aside,
    stage,
    take_back,
    usable_key,
)

router = APIRouter(prefix="/v1/loads", tags=["적재"])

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

_SPLIT_FILE = Say(
    "파일을 나누어 올리세요. 나눈 파일마다 첫 줄에 제목이 있어야 합니다.",
    "Split the file and import each part. Every part needs the header row.",
)

BatchId = Annotated[int, Field(ge=1, le=2**63 - 1)]


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    #: 알고도 넣기로 한 것.
    accept: Annotated[list[Stop], Field(max_length=5)] = []


def _unusable(error: UnusableFile) -> ApiError:
    return invalid(error.message, error.what_to_do, "file")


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
        body = await read_body(request, _SPLIT_FILE)
        try:
            found = await asyncio.to_thread(look, body)
        except UnusableFile as error:
            raise _unusable(error) from error
        digest = hashlib.sha256(body).digest()
        del body
    async with services(request).loader.connection() as conn:
        target = await read_table(conn, table) if table is not None else None
        if table is not None and target is None:
            raise no_table("table")
        await _propose(conn, found, target, name)
        loaded = await _find_loaded(conn, target.table_id, digest) if target else None
    return success(
        request.state.request_id,
        {**found, "sha256": digest.hex(), "table": table, "loaded_batch_id": loaded},
    )


async def _propose(
    conn: psycopg.AsyncConnection, found: dict[str, Any], target: Table | None, name: str
) -> None:
    """열마다 넣을 컬럼이나 새 이름을, 새 표이면 이름과 비슷한 표를 권한다."""
    columns = found["columns"]
    if target is None:
        taken: set[str] = set()
    else:
        # 숨긴 컬럼도 표에는 남아 있어 같은 이름으로는 더할 수 없다.
        cursor = await conn.execute(
            "SELECT name FROM catalog.column_entry WHERE table_id = %s", [target.table_id]
        )
        taken = {row[0] for row in await cursor.fetchall()}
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
    return conflict(
        Say(
            f"같은 파일이 이미 저장되어 있습니다({batch_id}번).",
            f"This file is already saved (No. {batch_id}).",
        ),
        Say(
            "다시 저장하려면 그 기록을 먼저 되돌리세요.",
            "To save it again, undo that import first.",
        ),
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
        if any(seals(column) for column in filled):
            await usable_key(conn)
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


async def _find_target(
    conn: psycopg.AsyncConnection, plan: LoadPlan, *, made: bool = False
) -> Table:
    """넣을 표. 새 표이고 아직 만들지 않았으면 확정한 모양으로 본다."""
    found = await read_table(conn, plan.table)
    if plan.new_table is None or made:
        if found is None:
            raise no_table("table")
        if not found.loadable:
            raise invalid(
                Say("파일을 가져올 수 없는 표입니다.", "You can't import files into this table."),
                Say("파일로 만든 표를 선택하세요.", "Choose a table that was created from a file."),
                "table",
            )
        return found
    cursor = await conn.execute("SELECT 1 FROM catalog.table_entry WHERE name = %s", [plan.table])
    if await cursor.fetchone() is not None:
        raise conflict(
            Say(
                "같은 이름의 표가 이미 있습니다. 숨긴 표일 수도 있습니다.",
                "A table with this name already exists. It may be hidden.",
            ),
            Say(
                "다른 이름을 입력하거나 그 표에 저장하세요.",
                "Use a different name, or save to that table.",
            ),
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
                Say("저장할 수 없는 컬럼이 있습니다.", "Some of these columns can't be saved to."),
                where=f"columns[{i}].column",
                what_to_do=Say(
                    "표의 컬럼을 확인하고 다시 선택하세요.",
                    "Check the table's columns and choose again.",
                ),
                retry="after_fix",
            )
        filled.append(known[chosen.column])
    absent = [c.label for c in known.values() if c.required and c not in filled]
    if absent:
        raise invalid(
            Say(
                f"필수 컬럼에 저장할 데이터를 선택하지 않았습니다: {', '.join(absent[:5])}",
                f"Some required columns have no data: {', '.join(absent[:5])}",
            ),
            Say(
                "필수 컬럼마다 파일의 컬럼을 선택하세요.",
                "Choose a column from the file for each required column.",
            ),
            "columns",
        )
    if plan.mode == "upsert" and not any(c.is_key for c in filled):
        raise invalid(
            Say(
                "키가 없는 표에는 덮어쓸 수 없습니다.",
                "You can't overwrite rows in a table without a key.",
            ),
            Say(
                "저장 방식에서 '추가'나 '전체 교체'를 선택하세요.",
                "Choose Add or Replace all instead.",
            ),
            "mode",
        )
    return filled


def _missing(table: Table, filled: list[Column]) -> list[str]:
    """이 파일에 없는 컬럼. 이미 있는 행은 앞 값을 그대로 둔다."""
    return [c.name for c in table.columns if not c.generated and c not in filled]


async def _read_batch(
    conn: psycopg.AsyncConnection,
    batch_id: int,
    person: Person,
    *,
    own: bool,
    lock: bool = True,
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
        WHERE b.batch_id = %s
          -- 프로그램이 보낸 조각은 여기서 보고 되돌리기만 한다. 넣는 길은 따로 있다.
          AND (NOT %s OR b.account_id = %s AND b.feed_id IS NULL)
        """
        + (" FOR UPDATE OF b" if lock else ""),
        [batch_id, own, person.account_id],
    )
    row = await cursor.fetchone()
    if row is None:
        raise ApiError(
            "not_found",
            Say("가져오기 기록을 찾을 수 없습니다.", "Import not found."),
            where="batch_id",
            what_to_do=Say(
                "기록을 새로고침하세요. 저장하지 않은 파일은 하루 뒤에 지워집니다.",
                "Reload the import history. Files that weren't saved are removed after a day.",
            ),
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
        raise invalid(
            Say(
                f"파일의 {(unanswered or wrong)[0] + 1}번째 컬럼이 선택한 내용과 맞지 않습니다.",
                f"Column {(unanswered or wrong)[0] + 1} of the file doesn't match what you chose.",
            ),
            Say(
                "파일을 다시 불러온 뒤 컬럼마다 저장할 곳을 선택하세요.",
                "Open the file again and choose where to save each column.",
            ),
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
        body = await read_body(request, _SPLIT_FILE)
        digest = hashlib.sha256(body).digest()
        async with tools.loader.connection() as conn, conn.transaction():
            batch = await _read_batch(conn, batch_id, person, own=True)
            if batch["status"] not in ("open", "staged"):
                raise _finished(batch)
            if digest != batch["sha256"]:
                raise conflict(
                    Say(
                        "처음 불러온 파일과 내용이 다릅니다.",
                        "This file is different from the one you opened first.",
                    ),
                    Say("파일을 다시 불러오세요.", "Open the file again."),
                    "file",
                )
            plan = LoadPlan.model_validate(batch["plan"])
            table = await _find_target(conn, plan, made=batch["table_id"] is not None)
            filled = _fill(plan, table)
            try:
                file, shape = await asyncio.to_thread(_open, body, plan)
                del body
                targets = _targets(plan, filled, shape)
                seal = await make_seal(conn, batch_id, filled)
                await stage(conn, batch_id, prepare_rows(file, shape, plan.reading, targets, seal))
            except UnusableFile as error:
                raise _unusable(error) from error
            except NumbersFound as found:
                raise conflict(
                    Say(
                        f"'{found.target.title}' 컬럼의 {found.line}번째 줄에 주민등록번호나 "
                        "카드번호로 보이는 값이 있습니다.",
                        f"Line {found.line} of '{found.target.title}' has a value that looks like "
                        "an ID or card number.",
                    ),
                    Say(
                        "이 컬럼의 번호 처리 방법을 먼저 선택하세요.",
                        "Choose how to handle numbers in this column first.",
                    ),
                    found.target.name,
                ) from found
            report = await _examine(conn, batch_id, plan, table, filled, rows_read=shape.rows)
            report["blank_lines"] = file.blank_lines
            await conn.execute(
                "UPDATE load.batch SET status = 'staged', report = %s, checked_as = %s"
                " WHERE batch_id = %s",
                [Jsonb(report), Jsonb(as_checked(filled)), batch_id],
            )
    return success(request.state.request_id, {"batch_id": batch_id, "report": report})


def _still_as_checked(filled: list[Column], before: list[list[Any]]) -> bool:
    now = as_checked(filled)
    if all(column_id == 0 for column_id, *_ in before):
        # 새 표는 검사할 때 아직 없어 컬럼의 번호가 없다.
        now = [[0, *rest] for _, *rest in now]
    return now == before


def _open(body: bytes, plan: LoadPlan) -> tuple[CsvFile, Shape]:
    file = open_csv(body, plan.reading.delimiter)
    return file, measure(file)


def _finished(batch: dict[str, Any]) -> ApiError:
    return conflict(
        Say("이미 되돌린 파일입니다.", "This import has already been undone.")
        if batch["status"] == "rolled_back"
        else Say("이미 저장한 파일입니다.", "This file has already been saved."),
        Say("다시 저장하려면 파일을 새로 불러오세요.", "To save it again, open the file again."),
    )


async def _pointing_to(conn: psycopg.AsyncConnection, table_id: int) -> list[tuple[str, str, str]]:
    """이 표의 컬럼을 가리키는 다른 표의 컬럼. (가리키는 표, 가리키는 컬럼, 가리켜진 컬럼).

    자기 표를 가리키는 것은 뺀다. 그 행도 함께 바뀌므로, 지금 있는 값으로 세면 틀린다.
    """
    cursor = await conn.execute(
        """
        SELECT ft.name, fc.name, tc.name
        FROM catalog.relation r
        JOIN catalog.column_entry fc ON fc.column_id = r.from_column
        JOIN catalog.table_entry ft ON ft.table_id = fc.table_id
        JOIN catalog.column_entry tc ON tc.column_id = r.to_column
        WHERE tc.table_id = %s AND fc.table_id <> tc.table_id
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
    for statement in steps.orphans(whole=plan.mode == "replace"):
        await conn.execute(statement)
    if any(c.is_key for c in filled):
        same_twice += await drop_repeats(conn, steps, plan.mode, made=table.table_id != 0)
    rejected = await set_aside(conn, batch_id)
    superseded = rejected.pop("superseded", 0)
    added = changed = same = gone = there = 0
    if table.table_id:
        added, changed, same = await read_counts(conn, steps.compare())
        gone, there = await read_counts(conn, steps.count_gone())
    else:
        staged = sql.SQL("SELECT count(*) FROM load.staged_row WHERE batch_id = {}")
        (added,) = await read_counts(conn, staged.format(sql.Literal(batch_id)))
    missing = _missing(table, filled)
    linked = 0
    if plan.mode == "replace" and gone and table.table_id:
        links = await _pointing_to(conn, table.table_id)
        if links:
            linked = (await read_counts(conn, steps.count_linked(links)))[0]
    stops: list[Stop] = []
    if sum(rejected.values()) > rows_read * WRONG_SHARE:
        stops.append("too_many_wrong")
    if superseded > rows_read * WRONG_SHARE:
        stops.append("too_many_superseded")
    if plan.mode == "replace" and gone > there * GONE_SHARE:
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
        "sealed_columns": [c.name for c in filled if seals(c)],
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
        raise busy() from error
    except psycopg.errors.UniqueViolation as error:
        # 같은 파일을 두 곳에서 함께 넣으면 하나만 들어간다.
        raise conflict(
            Say(
                "같은 파일이 방금 다른 곳에서 저장되었습니다.",
                "The same file was just saved from somewhere else.",
            ),
            Say("가져오기 기록을 확인하세요.", "Check the import history."),
        ) from error
    except psycopg.errors.ProgramLimitExceeded as error:
        raise invalid(
            Say(
                "한 행이나 키에 저장할 수 있는 크기를 넘는 행이 있습니다.",
                "A row or its key is too large to store.",
            ),
            Say(
                "컬럼을 나누어 두 표에 저장하거나, 키로 쓰는 값을 줄이세요.",
                "Split the columns into two tables, or use a shorter key.",
            ),
        ) from error
    if table is not None:
        async with tools.loader.connection() as conn:
            await conn.execute(sql.SQL("ANALYZE {}").format(table.place))
    return success(request.state.request_id, {"batch_id": batch_id, "report": report})


def _accepted(stops: list[Stop], accept: list[Stop]) -> None:
    left = [stop for stop in stops if stop not in accept]
    if left:
        raise ApiError(
            "needs_confirmation",
            Say(
                f"확인이 필요한 항목이 있어 저장하지 않았습니다: {', '.join(left)}",
                f"Not saved, because some items need your confirmation: {', '.join(left)}",
            ),
            where="accept",
            what_to_do=Say(
                "검사 결과를 확인하세요. 그래도 저장하려면 accept에 적어 보내세요.",
                "Review the check results. To save anyway, list them in accept.",
            ),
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
        raise conflict(
            Say("검사한 행이 없습니다.", "There are no checked rows."),
            Say("파일을 다시 불러오세요.", "Open the file again."),
        )
    plan = LoadPlan.model_validate(batch["plan"])
    table = await hold_table(conn, batch["table"])
    if table is None:
        raise no_table("table")
    filled = _fill(plan, table)
    if not _still_as_checked(filled, batch["checked_as"]):
        raise conflict(
            Say(
                "검사한 뒤에 컬럼 설정이 바뀌었습니다.", "Column settings changed after the check."
            ),
            _CHECK_AGAIN,
        )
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
        raise conflict(
            Say(
                "검사한 뒤에 표가 바뀌어서, 변경하거나 삭제하는 행이 늘었습니다.",
                "The table changed after the check, so more rows would be changed or deleted.",
            ),
            _CHECK_AGAIN,
        )
    _accepted(report["stops"], accept)
    if not report["added"] + report["changed"] + report["unchanged"]:
        raise invalid(
            Say("저장할 행이 없습니다.", "There are no rows to save."),
            Say(
                "오류가 있는 행을 고쳐서 파일을 다시 올리세요.",
                "Fix the rows with errors and import the file again.",
            ),
        )
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM load.feed WHERE table_id = %s)", [table.table_id]
    )
    fed = await cursor.fetchone() == (True,)
    await put(conn, steps, plan.mode, filled, fed=fed)
    await conn.execute("DELETE FROM load.staged_row WHERE batch_id = %s", [batch_id])
    await conn.execute(
        "UPDATE load.batch SET status = 'loaded', loaded_at = now(),"
        " load_order = nextval('load.load_order'), report = %s, titles = %s WHERE batch_id = %s",
        [Jsonb(report), Jsonb(_titles(plan, filled)), batch_id],
    )
    return report, table


_CHECK_AGAIN = Say(
    "다시 검사한 뒤 결과를 확인하고 저장하세요.", "Check again, review the results, then save."
)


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
    (count,) = await read_counts(conn, statement.format(sql.Literal(batch_id)))
    return count != expected


@router.post("/{batch_id}/rollback", summary="넣은 것을 되돌린다")
async def roll_back(request: Request, person: LoggedIn, batch_id: BatchId) -> JSONResponse:
    person.require(DATA_LOAD)
    async with services(request).loader.connection() as conn, conn.transaction():
        batch = await _read_batch(conn, batch_id, person, own=False)
        if batch["status"] != "loaded":
            raise conflict(
                Say("저장되어 있는 파일이 아닙니다.", "This import isn't saved in the table."),
                Say("가져오기 기록을 새로고침하세요.", "Reload the import history."),
            )
        await take_back(conn, batch["table"], [batch_id], person.account_id)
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
            WHERE b.status IN ('loaded', 'rolled_back') AND b.feed_id IS NULL
              AND (%s::text IS NULL OR t.name = %s)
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
        batch = await _read_batch(conn, batch_id, person, own=False, lock=False)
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
