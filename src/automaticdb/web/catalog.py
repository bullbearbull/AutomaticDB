"""표와 컬럼의 뜻을 읽는다."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import psycopg

from automaticdb.say import Say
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
    #: 받을 때 가린 번호의 종류. 원래 값은 기기로 확인해야 보인다.
    replacement: str | None
    #: 누구의 정보인지 알려 주는 컬럼인가.
    is_subject: bool
    #: 이 컬럼이 가리키는 표와 그 키.
    refers_to: str | None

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
            "replacement": self.replacement,
            "is_subject": self.is_subject,
            "refers_to": self.refers_to,
        }


@dataclass(frozen=True)
class Table:
    name: str
    label: str
    row_meaning: str
    description: str
    #: 누구의 정보인가. 비어 있으면 아직 묻지 않았다.
    subject: str | None
    #: 올린 파일로 만든 표인가. 그런 표에만 파일을 더 넣는다.
    accepts_files: bool
    columns: tuple[Column, ...]

    def find(self, name: str, where: str) -> Column:
        for column in self.columns:
            if column.name == name:
                return column
        raise ApiError(
            "column_not_available",
            Say(
                "요청한 컬럼 중에 사용할 수 없는 컬럼이 있습니다.",
                "Some of the requested columns aren't available.",
            ),
            where=where,
            what_to_do=Say(
                f"GET /v1/tables/{self.name}에서 사용할 수 있는 컬럼을 확인하세요.",
                f"Check the available columns with GET /v1/tables/{self.name}.",
            ),
            retry="after_fix",
        )


async def list_tables(conn: psycopg.AsyncConnection) -> list[dict[str, Any]]:
    # 줄 수는 PostgreSQL이 어림해 둔 것이다. 한 번도 세지 않은 표는 -1이라 빈 값으로 준다.
    cursor = await conn.execute(
        """
        SELECT t.name, t.label, t.row_meaning, nullif(c.reltuples, -1)::bigint,
               EXISTS (SELECT 1 FROM pg_attribute r
                       WHERE r.attrelid = c.oid AND r.attname = '_row_ref')
        FROM catalog.table_entry t
        JOIN pg_class c ON c.relname = t.name AND c.relnamespace = 'business'::regnamespace
        WHERE t.hidden_at IS NULL
        ORDER BY t.name
        """
    )
    return [
        {
            "name": name,
            "label": label,
            "row_meaning": meaning,
            "approx_rows": rows,
            "accepts_files": accepts,
        }
        for name, label, meaning, rows, accepts in await cursor.fetchall()
    ]


async def read_table(conn: psycopg.AsyncConnection, name: str, where: str) -> Table:
    missing = ApiError(
        "table_not_available",
        Say("표를 찾을 수 없습니다.", "Table not found."),
        where=where,
        what_to_do=Say(
            "표 목록(GET /v1/tables)에서 이름을 확인하세요.",
            "Check the name in the list of tables (GET /v1/tables).",
        ),
        retry="after_fix",
    )
    if not TABLE_NAME.fullmatch(name):
        raise missing
    # 타입과 빈 값을 허락하는지는 사전에 따로 적지 않고 실제 표에서 읽는다.
    cursor = await conn.execute(
        """
        SELECT t.label, t.row_meaning, t.description, t.subject,
               EXISTS (SELECT 1 FROM pg_attribute r
                       WHERE r.attrelid = c.oid AND r.attname = '_row_ref'),
               e.name, e.label, e.description, e.unit, e.is_key,
               e.sensitivity, e.sensitivity_status,
               format_type(a.atttypid, a.atttypmod), format_type(a.atttypid, -1), NOT a.attnotnull,
               e.replacement, e.number_system IS NOT NULL, pt.name || '.' || pc.name
        FROM catalog.table_entry t
        JOIN pg_class c ON c.relname = t.name AND c.relnamespace = 'business'::regnamespace
        -- 보이는 컬럼이 하나도 없어도 표의 뜻은 돌려준다. 지운 컬럼은 빼고 본다.
        LEFT JOIN catalog.column_entry e ON e.table_id = t.table_id AND e.hidden_at IS NULL
            AND EXISTS (SELECT 1 FROM pg_attribute x
                        WHERE x.attrelid = c.oid AND x.attname = e.name
                          AND NOT x.attisdropped)
        LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = e.name
            AND NOT a.attisdropped
        LEFT JOIN catalog.relation r ON r.from_column = e.column_id
        -- 숨긴 표와 컬럼의 이름은 가리키는 곳으로 알리지 않는다.
        LEFT JOIN catalog.column_entry pc ON pc.column_id = r.to_column
            AND pc.hidden_at IS NULL
        LEFT JOIN catalog.table_entry pt ON pt.table_id = pc.table_id
            AND pt.hidden_at IS NULL
        WHERE t.name = %s AND t.hidden_at IS NULL
        ORDER BY e.position
        """,
        [name],
    )
    rows = await cursor.fetchall()
    if not rows:
        raise missing
    label, row_meaning, description, subject, accepts = rows[0][:5]
    columns = tuple(Column(*row[5:]) for row in rows if row[5] is not None)
    return Table(name, label, row_meaning, description, subject, accepts, columns)
