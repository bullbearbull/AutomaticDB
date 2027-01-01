"""조회 조건과 순서. DB 없이 만드는 SQL로 본다."""

from __future__ import annotations

import pytest

from automaticdb.web.catalog import Column, Table
from automaticdb.web.envelope import ApiError
from automaticdb.web.query import Condition, Order, QueryRequest, build


def _column(name: str, type_: str, base_type: str, *, is_key: bool = False) -> Column:
    return Column(
        name=name,
        label=name,
        description="",
        unit=None,
        is_key=is_key,
        sensitivity="L0",
        sensitivity_status="known",
        type=type_,
        base_type=base_type,
        nullable=True,
        replacement=None,
        is_subject=False,
        refers_to=None,
    )


def _table(*columns: Column) -> Table:
    return Table(
        name="sample_order",
        label="주문",
        row_meaning="한 줄",
        description="",
        subject=None,
        accepts_files=False,
        columns=columns,
    )


def _sql(table: Table, request: QueryRequest) -> str:
    _, statement, _ = build(table, request)
    return statement.as_string(None)


def test_starts_with_works_on_a_fixed_length_text_column() -> None:
    table = _table(_column("code", "character(6)", "character"))
    request = QueryRequest(
        table="sample_order",
        where=[Condition(column="code", op="starts_with", value="AB-")],
    )
    assert "starts_with" in _sql(table, request)


@pytest.mark.parametrize(
    ("type_", "base_type", "value"),
    [
        ("timestamp with time zone", "timestamp with time zone", "09:00:00+09:00"),
        ("timestamp without time zone", "timestamp without time zone", "09:00:00"),
    ],
)
def test_a_time_without_a_date_is_not_guessed_as_today(
    type_: str, base_type: str, value: str
) -> None:
    table = _table(_column("seen_at", type_, base_type))
    request = QueryRequest(
        table="sample_order",
        where=[Condition(column="seen_at", op="eq", value=value)],
    )
    with pytest.raises(ApiError) as caught:
        build(table, request)
    assert caught.value.code == "invalid_request"
    assert caught.value.where == "where[0]"


def test_rows_of_a_table_without_a_key_still_have_a_fixed_order() -> None:
    table = _table(
        _column("amount", "numeric", "numeric"),
        _column("note", "json", "json"),
    )
    request = QueryRequest(
        table="sample_order",
        order_by=[Order(column="amount")],
    )
    text = _sql(table, request)
    # 같은 금액끼리도 늘 같은 순서여야 한다. json은 그대로 정렬할 수 없어 글자로 본다.
    ordering = text.split("ORDER BY", 1)[1]
    assert '"t"."amount"::text' in ordering
    assert '"t"."note"::text' in ordering
