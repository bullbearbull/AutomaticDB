"""가려 둔 번호의 원래 값을 연다. 기기로 확인한 뒤에만 부른다."""

from __future__ import annotations

import json
from base64 import b64encode
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from automaticdb.access.change import RevealNumbers
from automaticdb.keeper import number_key
from automaticdb.keeper.database import Refusal, record, writer
from automaticdb.loading.sealing import BatchOpener, CannotOpen, seal_answer


def check(conn: psycopg.Connection, change: RevealNumbers) -> None:
    with writer(conn) as schema:
        _find_rows(schema, change)


def _find_rows(schema: psycopg.Connection, change: RevealNumbers) -> tuple[int, list[Any]]:
    """컬럼과, 볼 행마다 그 행을 가리키는 난수. 차례는 받은 그대로다."""
    columns = schema.execute(
        """
        SELECT e.column_id, e.name, e.is_key, format_type(a.atttypid, a.atttypmod)
        FROM catalog.table_entry t
        JOIN catalog.column_entry e USING (table_id)
        JOIN pg_class c ON c.relname = t.name AND c.relnamespace = 'business'::regnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = e.name AND NOT a.attisdropped
        WHERE t.name = %s AND t.hidden_at IS NULL AND e.hidden_at IS NULL
          AND (e.is_key OR (e.name = %s AND e.replacement IS DISTINCT FROM 'keep'
                            AND e.replacement IS NOT NULL))
        ORDER BY e.position
        """,
        [change.table, change.column],
    ).fetchall()
    keys = [(name, kind) for _, name, is_key, kind in columns if is_key]
    chosen = [column_id for column_id, name, _, _ in columns if name == change.column]
    if not keys or not chosen:
        raise Refusal("no_such_column")
    statement = sql.SQL("SELECT _row_ref FROM {} WHERE {}").format(
        sql.Identifier("business", change.table),
        sql.SQL(" AND ").join(
            sql.SQL("{} = CAST(%s::text AS {})").format(sql.Identifier(name), sql.SQL(kind))
            for name, kind in keys
        ),
    )
    found = []
    for row in change.rows:
        if len(row) != len(keys):
            raise Refusal("no_such_row")
        try:
            place = schema.execute(statement, row).fetchone()
        except psycopg.DataError as error:
            raise Refusal("no_such_row") from error
        if place is None:
            raise Refusal("no_such_row")
        found.append(place[0])
    return chosen[0], found


def reveal(
    conn: psycopg.Connection, keys: Path, account_id: int, change: RevealNumbers, answer_key: str
) -> dict[str, Any]:
    with writer(conn) as schema:
        column_id, places = _find_rows(schema, change)
        sealed = schema.execute(
            """
            SELECT DISTINCT ON (v.row_ref) v.row_ref, v.sealed, v.batch_id, k.key_id, k.wrapped
            FROM load.sealed_value v
            JOIN load.batch_key k USING (batch_id)
            JOIN load.batch b USING (batch_id)
            WHERE v.column_id = %s AND v.row_ref = ANY (%s)
            ORDER BY v.row_ref, b.load_order DESC
            """,
            [column_id, places],
        ).fetchall()
    openers: dict[int, BatchOpener] = {}
    values: dict[Any, str] = {}
    try:
        for place, text, batch_id, key_id, wrapped in sealed:
            if text is None:
                continue
            if batch_id not in openers:
                private = number_key.read(keys, key_id)
                if private is None:
                    raise Refusal("number_key_missing")
                openers[batch_id] = BatchOpener(wrapped, private)
            values[place] = openers[batch_id].open(text)
    except CannotOpen as error:
        raise Refusal("number_key_missing") from error
    # 누가 어느 행의 것을 봤는지 남긴다. 값은 남기지 않는다.
    record(
        conn,
        account_id,
        "number.reveal",
        {"table": change.table, "column": change.column, "rows": [str(place) for place in places]},
        f"가려진 번호의 원래 값을 표시했습니다: {len(places)}행",
    )
    answer = json.dumps([values.get(place) for place in places], ensure_ascii=False)
    return {"sealed": b64encode(seal_answer(answer, bytes.fromhex(answer_key))).decode()}
