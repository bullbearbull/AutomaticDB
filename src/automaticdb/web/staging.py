"""파일을 넣을 때와 프로그램이 보낸 조각을 넣을 때 함께 쓰는 것."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import psycopg
from fastapi import Request
from psycopg import sql

from automaticdb.loading.numbers import WHOLE
from automaticdb.loading.plan import Mode
from automaticdb.loading.rows import Staged
from automaticdb.loading.sealing import BatchSeal
from automaticdb.say import Say
from automaticdb.web.envelope import ApiError
from automaticdb.web.load_sql import Column, LoadSql, Table, changed_since, read_table, undo

#: 한 번에 받는 본문의 크기.
MOST_BYTES = 50 * 1024 * 1024
#: 틀린 행이나 밀린 행이 이만큼을 넘으면 사람에게 다시 묻는다.
WRONG_SHARE = 0.05
#: 통째로 바꿀 때 지워지는 행이 이만큼을 넘으면 사람에게 다시 묻는다.
GONE_SHARE = 0.2
#: 행이 이만큼도 안 되면 하나씩 찾아 견줘도 빠르다.
_FEW_ROWS = 2000


def conflict(message: Say, what_to_do: Say, where: str | None = None) -> ApiError:
    return ApiError("conflict", message, where=where, what_to_do=what_to_do, retry="after_fix")


def invalid(message: Say, what_to_do: Say, where: str | None = None) -> ApiError:
    return ApiError(
        "invalid_request", message, where=where, what_to_do=what_to_do, retry="after_fix"
    )


async def read_body(request: Request, what_to_do: Say, most: int = MOST_BYTES) -> bytes:
    """본문을 끝까지 받는다. `what_to_do`는 너무 클 때 할 일이다."""
    too_large = ApiError(
        "too_large",
        Say(
            f"한 번에 {most // 1024 // 1024}MB까지 받을 수 있습니다.",
            f"Up to {most // 1024 // 1024} MB can be sent at a time.",
        ),
        where=None,
        what_to_do=what_to_do,
        retry="after_fix",
    )
    body = bytearray()
    received = 0
    async for part in request.stream():
        received += len(part)
        if received <= most:
            body += part
            continue
        # 보내는 중에 끊으면 까닭이 전해지지 않는다. 조금 넘은 것은 버리며 끝까지 받는다.
        body.clear()
        if received > most * 2:
            raise too_large
    if received > most:
        raise too_large
    return bytes(body)


def no_table(where: str) -> ApiError:
    return ApiError(
        "table_not_available",
        Say("표를 찾을 수 없습니다.", "Table not found."),
        where=where,
        what_to_do=Say(
            "표 목록(GET /v1/tables)에서 이름을 확인하세요.",
            "Check the name in the list of tables (GET /v1/tables).",
        ),
        retry="after_fix",
    )


def busy() -> ApiError:
    return ApiError(
        "unavailable",
        Say("다른 작업이 이 표를 사용하고 있습니다.", "Another task is using this table."),
        where=None,
        what_to_do=Say("잠시 뒤에 다시 시도하세요.", "Try again shortly."),
        retry="later",
    )


def seals(column: Column) -> bool:
    return column.replacement in WHOLE or column.replacement == "inside"


async def usable_key(conn: psycopg.AsyncConnection) -> tuple[str, bytes]:
    """번호를 잠글 열쇠. 여는 쪽을 잃어버렸으면 다시 열 수 없는 값을 새로 만들지 않는다."""
    cursor = await conn.execute(
        "SELECT key_id, public_key, available FROM load.number_key ORDER BY created_at DESC LIMIT 1"
    )
    row = await cursor.fetchone()
    if row is None or not row[2]:
        raise conflict(
            Say(
                "가려진 번호의 암호화 키가 서버 PC에 없습니다.",
                "The encryption key for masked numbers isn't on the server.",
            ),
            Say(
                "서버 PC의 터미널에서 `automaticdb number-key --restore`를 실행하고, 보관해 둔 "
                "키를 입력하세요.",
                "Run `automaticdb number-key --restore` in a terminal on the server and enter "
                "the key you kept.",
            ),
        )
    return row[0], row[1]


def as_checked(filled: list[Column]) -> list[list[Any]]:
    """대기 표의 값을 만들 때 쓴 규칙. 번호를 어떻게 가렸는지, 어느 타입으로 봤는지,
    무엇을 가리키는지."""
    return [
        [
            c.column_id,
            c.name,
            c.type,
            c.replacement,
            c.is_key,
            c.required,
            list(c.parent) if c.parent else None,
        ]
        for c in filled
    ]


async def hold_run(
    conn: psycopg.AsyncConnection, service: str, run_id: str, *, undo: bool = False
) -> bool:
    """이미 되돌린 수집인가. 되돌리는 동안에는 그 수집의 조각이 새로 들어오지 못한다."""
    lock = "pg_advisory_xact_lock" if undo else "pg_advisory_xact_lock_shared"
    try:
        await conn.execute(
            sql.SQL("SELECT {}(hashtextextended(%s, 0))").format(sql.Identifier(lock)),
            [f"{service}/{run_id}"],
        )
    except psycopg.errors.LockNotAvailable as error:
        raise busy() from error
    cursor = await conn.execute(
        "SELECT 1 FROM load.undone_run WHERE service = %s AND run_id = %s", [service, run_id]
    )
    return await cursor.fetchone() is not None


async def hold_table(conn: psycopg.AsyncConnection, name: str) -> Table | None:
    """표를 잠그고 읽는다. 잠그는 사이에 컬럼의 설정이 바뀌었을 수 있어 잠근 뒤에 다시 읽는다."""
    table = await read_table(conn, name)
    if table is None:
        return None
    await conn.execute(LoadSql(table, [], 0).lock())
    return await read_table(conn, name)


async def make_seal(
    conn: psycopg.AsyncConnection, batch_id: int, filled: list[Column]
) -> BatchSeal | None:
    """이 묶음의 번호를 잠글 열쇠. 가리는 컬럼이 없으면 None."""
    if not any(seals(column) for column in filled):
        return None
    key_id, public = await usable_key(conn)
    seal = BatchSeal(public)
    await conn.execute("DELETE FROM load.batch_key WHERE batch_id = %s", [batch_id])
    await conn.execute(
        "INSERT INTO load.batch_key VALUES (%s, %s, %s)", [batch_id, key_id, seal.wrapped]
    )
    return seal


async def stage(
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
        rows = 0
        while (chunk := await asyncio.to_thread(next, chunks, None)) is not None:
            rows += len(chunk)
            for row in chunk:
                await copy.write_row((batch_id, *row))
    # DB가 견줄 방법을 고르게 줄 수를 어림한다. 적은 행은 앞에 어림한 것이 클 때만 다시 한다.
    # 그러지 않으면 작은 조각을 넣을 때마다 업무 표를 처음부터 읽을 수 있다.
    if rows > _FEW_ROWS:
        return await _estimate(conn)
    cursor = await conn.execute(
        "SELECT reltuples > %s FROM pg_class WHERE oid = 'load.staged_row'::regclass", [_FEW_ROWS]
    )
    if await cursor.fetchone() == (True,):
        await conn.execute("ANALYZE (SKIP_LOCKED) load.staged_row")


async def _estimate(conn: psycopg.AsyncConnection) -> None:
    """많은 행을 받은 뒤에 어림한다. 어림하지 못하면 DB가 몇 행뿐인 줄 알고 하나씩 견줘,
    몇 초면 될 일이 몇 시간이 된다."""
    try:
        async with conn.transaction():
            # DB가 스스로 치우던 것은 1초쯤 기다리면 비켜 준다.
            await conn.execute("SET LOCAL lock_timeout = '2s'")
            await conn.execute("ANALYZE load.staged_row")
            await conn.execute("SET LOCAL lock_timeout = DEFAULT")
    except psycopg.errors.LockNotAvailable:
        # 다른 큰 것도 검사하는 중이다. 오래 기다리지 않고, 이번에는 한꺼번에 견주게 한다.
        await conn.execute("SET LOCAL enable_nestloop = off")


async def read_counts(conn: psycopg.AsyncConnection, statement: sql.Composed) -> tuple[int, ...]:
    """세기만 하는 문장의 답."""
    row = await (await conn.execute(statement)).fetchone()
    return tuple(row or ())


async def drop_repeats(
    conn: psycopg.AsyncConnection, steps: LoadSql, mode: Mode, *, made: bool = True
) -> int:
    """키가 겹친 행을 하나만 남긴다. 값까지 똑같아 버린 행의 수를 돌려준다.

    `made`가 거짓이면 표를 아직 만들지 않아 받은 것 안에서만 본다.
    """
    (repeats,) = await read_counts(conn, steps.has_repeats())
    if mode == "append":
        inside, outside = steps.repeated_in_append()
        if repeats:
            await conn.execute(inside)
        if made:
            await conn.execute(outside)
        return 0
    if not repeats:
        return 0
    same_twice = (await conn.execute(steps.same_twice())).rowcount
    await conn.execute(steps.superseded())
    return same_twice


async def set_aside(conn: psycopg.AsyncConnection, batch_id: int) -> dict[str, int]:
    """틀린 행을 대기 표에서 빼고, 오류마다 센 수를 돌려준다. 값은 남기지 않는다."""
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
    return dict(await cursor.fetchall())


async def put(
    conn: psycopg.AsyncConnection, steps: LoadSql, mode: Mode, filled: list[Column], *, fed: bool
) -> None:
    """검사를 마친 행을 업무 표에 넣는다. `fed`는 프로그램이 넣는 표인가다."""
    if mode == "replace":
        for statement in steps.delete_gone():
            await conn.execute(statement)
    if any(c.is_key for c in filled):
        for statement in steps.update_changed():
            await conn.execute(statement)
    if filled:
        await conn.execute(steps.insert_new())
    for statement in steps.store_sealed():
        await conn.execute(statement)
    if fed and mode != "append" and any(c.is_key for c in filled):
        await conn.execute(steps.note_seen())


async def take_back(
    conn: psycopg.AsyncConnection, name: str, batches: list[int], account_id: int
) -> None:
    """이 묶음들이 표에 넣은 것을 되돌린다."""
    try:
        table = await hold_table(conn, name)
        if table is None:
            raise no_table("batch_id")
        later = await changed_since(conn, table, batches)
        if later is not None:
            called = await _call_batch(conn, later)
            raise conflict(
                Say(
                    f"나중에 저장한 데이터가 같은 행을 사용하고 있습니다: {called.ko}",
                    f"Data saved later uses the same rows: {called.en}",
                ),
                Say("나중에 저장한 것부터 되돌리세요.", "Undo the later one first."),
            )
        for statement in undo(table, batches):
            await conn.execute(statement)
        await conn.execute(
            "UPDATE load.batch SET status = 'rolled_back', rolled_back_at = now(),"
            " rolled_back_by = %s WHERE batch_id = ANY (%s)",
            [account_id, batches],
        )
    except psycopg.errors.LockNotAvailable as error:
        raise busy() from error
    except (psycopg.IntegrityError, psycopg.DataError) as error:
        raise conflict(
            Say(
                "그 뒤에 표의 구조나 행이 바뀌어 되돌릴 수 없습니다.",
                "This can't be undone because the table's structure or rows changed afterward.",
            ),
            Say("나중에 한 변경을 먼저 되돌리세요.", "Undo the later changes first."),
        ) from error


async def _call_batch(conn: psycopg.AsyncConnection, batch_id: int) -> Say:
    """화면에서 찾을 수 있는 이름. 프로그램이 보낸 조각은 번호가 아니라 수집으로 보인다."""
    cursor = await conn.execute(
        "SELECT run_id, piece_no FROM load.batch WHERE batch_id = %s", [batch_id]
    )
    run_id, piece_no = await cursor.fetchone() or (None, None)
    return (
        Say(f"수집 {run_id}의 {piece_no}번 전송", f"piece {piece_no} of run {run_id}")
        if run_id
        else Say(f"{batch_id}번", f"No. {batch_id}")
    )
