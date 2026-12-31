"""조회. SQL을 받지 않고 정해진 칸으로만 받는다."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Coroutine
from decimal import Decimal
from typing import Annotated, Any, Literal

import psycopg
from fastapi import Request, Response
from fastapi.routing import APIRoute
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

from automaticdb.say import Say
from automaticdb.web.catalog import Column, Table
from automaticdb.web.envelope import ApiError

MAX_ROWS = 1000

Number = Annotated[Decimal, WithJsonSchema({"type": "number"})]
#: float은 숫자가 아닌 NaN과 Infinity만 온다.
Scalar = str | bool | int | Number | float
Name = Annotated[str, Field(min_length=1, max_length=63)]


class _ExactRequest(Request):
    """본문의 소수를 적힌 그대로 읽는다. 파이썬의 float은 열일곱 자리쯤에서 깎는다."""

    async def json(self) -> Any:
        return json.loads(await self.body(), parse_float=Decimal)


class ExactRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def read_exactly(request: Request) -> Response:
            return await handle(_ExactRequest(request.scope, request.receive))

        return read_exactly


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Condition(_Strict):
    column: Name
    op: Literal["eq", "ne", "gt", "lt", "between", "in", "is_null", "starts_with"]
    value: Scalar | Annotated[list[Scalar], Field(min_length=1, max_length=1000)] | None = None


class Order(_Strict):
    column: Name
    dir: Literal["asc", "desc"] = "asc"


class QueryRequest(_Strict):
    table: Name
    select: Annotated[list[Name], Field(min_length=1, max_length=200)] | None = None
    where: Annotated[list[Condition], Field(max_length=50)] = []
    order_by: Annotated[list[Order], Field(max_length=20)] = []
    limit: Annotated[int, Field(ge=1, le=MAX_ROWS)] = 100


def _invalid(message: Say, where: str, what_to_do: Say) -> ApiError:
    return ApiError(
        "invalid_request", message, where=where, what_to_do=what_to_do, retry="after_fix"
    )


def _as_text(value: Scalar, where: str) -> str:
    """DB에는 글자로 넘기고, 타입으로 바꾸는 일은 DB가 한다."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and not math.isfinite(value):
        raise _invalid(
            Say("숫자가 아닌 값입니다.", "The value isn't a number."),
            where,
            Say("숫자는 문자열로 보내세요.", "Send numbers as strings."),
        )
    text = str(value)
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError:
        encoded = b"\x00"
    if b"\x00" in encoded:
        raise _invalid(
            Say("사용할 수 없는 문자가 있습니다.", "The value has characters that can't be used."),
            where,
            Say(
                "NUL 문자와 짝이 맞지 않는 서로게이트 문자를 빼세요.",
                "Remove NUL characters and unpaired surrogates.",
            ),
        )
    return text


def _reference(column: Column) -> sql.Identifier:
    """표의 컬럼. 이름만 적으면 정렬할 때 글자로 바꾼 답의 컬럼을 가리키게 된다."""
    return sql.Identifier("t", column.name)


_ZONED = re.compile(r"[0-9](Z|[+-][0-9]{2}(:?[0-9]{2})?)$", re.IGNORECASE)
# 연도가 네 자리인 날짜. `2026-12-24`, `2026/1/5`, `20261224`를 받는다.
_DATED = re.compile(r"[0-9]{4,}([-/.])[0-9]{1,2}\1[0-9]{1,2}|(?<![0-9.])[0-9]{8}(?![0-9])")


def _check_zone(column: Column, value: Any, where: str) -> None:
    """날짜나 시간대가 없는 시각을 오늘 날짜나 서버의 시간대로 짐작하지 않는다."""
    if not column.type.startswith("timestamp") or value is None or isinstance(value, bool):
        return
    for one in value if isinstance(value, list) else [value]:
        text = str(one).strip()
        if text.lower() in ("infinity", "-infinity", "epoch"):
            continue
        if not _DATED.search(text):
            raise _invalid(
                Say("시각에 날짜가 없습니다.", "The time has no date."),
                where,
                Say(
                    "2026-12-24T09:00:00처럼 날짜까지 적으세요.",
                    "Write the date too, like 2026-12-24T09:00:00.",
                ),
            )
        if column.type != "timestamp with time zone":
            continue
        # 날짜만 적은 `2026-12-24`의 끝도 `-24`여서, 시각이 있는지를 함께 본다.
        if ":" not in text or not _ZONED.search(text):
            raise _invalid(
                Say("시각에 시간대가 없습니다.", "The time has no time zone."),
                where,
                Say(
                    "2026-12-24T09:00:00+09:00처럼 적으세요.",
                    "Write it like 2026-12-24T09:00:00+09:00.",
                ),
            )


def _condition(table: Table, item: Condition, where: str) -> tuple[sql.Composable, list[Any]]:
    column = table.find(item.column, where)
    name = _reference(column)
    _check_zone(column, item.value, where)
    # 타입의 이름은 부른 쪽이 아니라 DB의 목록에서 온 것이다.
    cast = sql.SQL("CAST(%s::text AS {})").format(sql.SQL(column.base_type))
    if item.op == "is_null":
        if item.value is not None and not isinstance(item.value, bool):
            raise _invalid(
                Say("is_null의 값은 true나 false여야 합니다.", "is_null takes true or false."),
                where,
                Say("값을 빼거나 고치세요.", "Remove or fix the value."),
            )
        return sql.SQL("{} IS NOT NULL" if item.value is False else "{} IS NULL").format(name), []
    if item.op in ("between", "in"):
        if not isinstance(item.value, list) or (item.op == "between" and len(item.value) != 2):
            raise _invalid(
                Say(
                    "값이 목록이어야 합니다. between에는 값이 두 개 필요합니다.",
                    "The value must be a list. between takes two values.",
                ),
                where,
                Say("value를 목록으로 보내세요.", "Send value as a list."),
            )
        values = [_as_text(v, where) for v in item.value]
        if item.op == "between":
            return sql.SQL("{} BETWEEN {} AND {}").format(name, cast, cast), values
        choices = sql.SQL(", ").join([cast] * len(values))
        return sql.SQL("{} IN ({})").format(name, choices), values
    if item.value is None or isinstance(item.value, list):
        raise _invalid(
            Say("값이 하나 있어야 합니다.", "Exactly one value is required."),
            where,
            Say("빈 값을 찾으려면 is_null을 사용하세요.", "Use is_null to find empty values."),
        )
    text = _as_text(item.value, where)
    if item.op == "starts_with":
        # 길이가 정해진 글자(character)도 텍스트다.
        if column.type != "text" and not column.type.startswith("character"):
            raise _invalid(
                Say(
                    "starts_with는 텍스트 컬럼에만 사용할 수 있습니다.",
                    "starts_with works only on text columns.",
                ),
                where,
                Say("between이나 eq를 사용하세요.", "Use between or eq."),
            )
        return sql.SQL("starts_with({}, %s::text)").format(name), [text]
    # 빈 값도 "다르다"에 든다. SQL의 <>는 빈 값을 아무 말 없이 뺀다.
    operator = {"eq": "=", "ne": "IS DISTINCT FROM", "gt": ">", "lt": "<"}[item.op]
    return sql.SQL("{} " + operator + " {}").format(name, cast), [text]


def _value(column: Column) -> sql.Composable:
    """값은 참과 거짓만 빼고 모두 글자로 준다. 큰 수와 소수가 받는 쪽에서 깎이지 않는다."""
    name = _reference(column)
    if column.type == "boolean":
        return name
    if column.type.startswith("timestamp"):
        # ISO 8601 모양. DB의 글자는 날짜와 시각 사이가 빈칸이다.
        text = sql.SQL("regexp_replace({}::text, ' ', 'T')").format(name)
        if column.type.endswith("with time zone"):
            # DB는 `+09`까지만 적는다. 분까지 있어야 읽는 프로그램이 많다.
            text = sql.SQL("regexp_replace({}, '([+-][0-9]{{2}})$', '\\1:00')").format(text)
        return text
    return sql.SQL("{}::text").format(name)


def build(table: Table, request: QueryRequest) -> tuple[list[Column], sql.Composed, list[Any]]:
    if request.select is None:
        columns = list(table.columns)
    else:
        if len(set(request.select)) != len(request.select):
            raise _invalid(
                Say("같은 컬럼이 두 번 있습니다.", "The same column appears twice."),
                "select",
                Say("중복된 이름을 빼세요.", "Remove the duplicate name."),
            )
        columns = [table.find(name, f"select[{i}]") for i, name in enumerate(request.select)]
    parts: list[sql.Composable] = [
        sql.SQL("SELECT {} FROM {} AS t").format(
            sql.SQL(", ").join(_value(c) for c in columns), sql.Identifier("business", table.name)
        )
    ]
    values: list[Any] = []
    conditions = []
    for i, item in enumerate(request.where):
        text, more = _condition(table, item, f"where[{i}]")
        conditions.append(text)
        values += more
    if conditions:
        parts.append(sql.SQL("WHERE ") + sql.SQL(" AND ").join(conditions))
    # 빈 값은 어느 쪽으로 정렬해도 끝에 둔다.
    order: list[sql.Composable] = [
        sql.SQL("{} DESC NULLS LAST" if o.dir == "desc" else "{} NULLS LAST").format(
            _reference(table.find(o.column, f"order_by[{i}]"))
        )
        for i, o in enumerate(request.order_by)
    ]
    # 같은 요청에 늘 같은 순서로 답하도록 기본 키를 끝에 더한다.
    named = {o.column for o in request.order_by}
    order += [_reference(c) for c in table.columns if c.is_key and c.name not in named]
    if not any(c.is_key for c in table.columns):
        # 키가 없으면 모든 컬럼을 글자로 견주어 동점인 행의 순서까지 정한다.
        # json처럼 그대로 정렬할 수 없는 타입도 글자로는 견줄 수 있다.
        order += [sql.SQL("{}::text").format(_reference(c)) for c in table.columns]
    if order:
        parts.append(sql.SQL("ORDER BY ") + sql.SQL(", ").join(order))
    # 하나 더 읽어서 뒤에 남은 행이 있는지 안다.
    parts.append(sql.SQL("LIMIT {}").format(sql.Literal(request.limit + 1)))
    return columns, sql.SQL(" ").join(parts), values


async def run(
    conn: psycopg.AsyncConnection, table: Table, request: QueryRequest
) -> tuple[dict[str, Any], bool]:
    """조회의 답과, 뒤에 남은 행이 있는지."""
    columns, statement, values = build(table, request)
    try:
        rows = await (await conn.execute(statement, values)).fetchall()
    except psycopg.errors.QueryCanceled as error:
        raise ApiError(
            "unavailable",
            Say("조회가 너무 오래 걸려 중단했습니다.", "The query took too long and was stopped."),
            where=None,
            what_to_do=Say("조건을 추가해 범위를 좁히세요.", "Add conditions to narrow it down."),
            retry="after_fix",
        ) from error
    except psycopg.errors.UndefinedFunction as error:
        raise _invalid(
            Say(
                "이 타입의 컬럼에는 사용할 수 없는 조건이나 정렬이 있습니다.",
                "A condition or sort doesn't work on this type of column.",
            ),
            "where",
            Say(
                "is_null만 사용하거나 다른 컬럼으로 검색하세요.",
                "Use only is_null, or filter by another column.",
            ),
        ) from error
    except psycopg.DataError as error:
        raise _invalid(
            Say(
                "조건의 값이 컬럼의 타입에 맞지 않습니다.",
                "A condition's value doesn't fit the column type.",
            ),
            "where",
            Say(
                f"GET /v1/tables/{table.name}에서 컬럼의 타입을 확인하세요.",
                f"Check the column types with GET /v1/tables/{table.name}.",
            ),
        ) from error
    data = {
        "table": table.name,
        "policy": {"destination": {"id": None, "kind": "internal"}, "policy_version": 0},
        "columns": [{**column.describe(), "delivered": "raw"} for column in columns],
        "withheld": [],
        "rows": [list(row) for row in rows[: request.limit]],
    }
    return data, len(rows) > request.limit
