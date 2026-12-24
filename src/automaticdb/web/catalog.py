"""표와 컬럼의 뜻을 읽는다."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import psycopg

from automaticdb.web.envelope import ApiError

#: 컬럼마다 내보내기를 정하는 기능이 생기기 전에는 모두 막힌 것으로 싣는다.
EGRESS_SETTING = "block"

#: 표의 이름으로 쓰는 글자. 마이그레이션의 규칙과 같다.
TABLE_NAME = re.compile("[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class Column:
    name: str
    label: str
    description: str
    unit: str | None
    is_key: bool
    sensitivity: str
    sensitivity_status: str
    type: str
    #: 길이와 자릿수를 뺀 타입. 조건의 값을 `varchar(3)`으로 바꾸면 뒤가 잘려 다른 값이 된다.
    base_type: str
    nullable: bool

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "unit": self.unit,
            "type": self.type,
            "nullable": self.nullable,
            "is_key": self.is_key,
            "setting": EGRESS_SETTING,
            "sensitivity": self.sensitivity,
            "sensitivity_status": self.sensitivity_status,
        }


@dataclass(frozen=True)
class Table:
    name: str
    label: str
    row_meaning: str
    description: str
    columns: tuple[Column, ...]

    def find(self, name: str, where: str) -> Column:
        for column in self.columns:
            if column.name == name:
                return column
        raise ApiError(
            "column_not_available",
            "요청한 컬럼 가운데 쓸 수 없는 것이 있습니다.",
            where=where,
            what_to_do=f"GET /v1/tables/{self.name} 로 쓸 수 있는 컬럼을 확인하세요.",
            retry="after_fix",
        )


async def list_tables(conn: psycopg.AsyncConnection) -> list[dict[str, Any]]:
    # 줄 수는 PostgreSQL이 어림해 둔 것이다. 한 번도 세지 않은 표는 -1이라 빈 값으로 준다.
    cursor = await conn.execute(
        """
        SELECT t.name, t.label, t.row_meaning, nullif(c.reltuples, -1)::bigint
        FROM catalog.table_entry t
        JOIN pg_class c ON c.relname = t.name AND c.relnamespace = 'business'::regnamespace
        ORDER BY t.name
        """
    )
    return [
        {"name": name, "label": label, "row_meaning": meaning, "approx_rows": rows}
        for name, label, meaning, rows in await cursor.fetchall()
    ]


async def read_table(conn: psycopg.AsyncConnection, name: str, where: str) -> Table:
    missing = ApiError(
        "table_not_available",
        "그런 표가 없습니다.",
        where=where,
        what_to_do="GET /v1/tables 로 쓸 수 있는 표를 확인하세요.",
        retry="after_fix",
    )
    if not TABLE_NAME.fullmatch(name):
        raise missing
    # 타입과 빈 값을 허락하는지는 사전에 따로 적지 않고 실제 표에서 읽는다.
    cursor = await conn.execute(
        """
        SELECT t.label, t.row_meaning, t.description,
               e.name, e.label, e.description, e.unit, e.is_key,
               e.sensitivity, e.sensitivity_status,
               format_type(a.atttypid, a.atttypmod), format_type(a.atttypid, -1), NOT a.attnotnull
        FROM catalog.table_entry t
        JOIN catalog.column_entry e USING (table_id)
        JOIN pg_class c ON c.relname = t.name AND c.relnamespace = 'business'::regnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = e.name AND NOT a.attisdropped
        WHERE t.name = %s
        ORDER BY e.position
        """,
        [name],
    )
    rows = await cursor.fetchall()
    if not rows:
        raise missing
    label, row_meaning, description = rows[0][:3]
    return Table(name, label, row_meaning, description, tuple(Column(*row[3:]) for row in rows))
