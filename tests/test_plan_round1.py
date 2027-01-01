"""사람이 확정한 계획의 모양 — 첫 회에 찾은 것."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from automaticdb.loading.plan import (
    ROW_NUMBER,
    AddColumn,
    FeedColumn,
    FeedPlan,
    NewColumn,
    NewTable,
)


def test_a_key_column_cannot_take_the_automatic_row_number_name() -> None:
    # 'Row No' 같은 제목은 DB 이름으로 row_no를 권하고, 화면은 고유한 코드 컬럼을 키로 골라 둔다.
    # 키가 있다고 이 이름을 허락하면 화면이 이 컬럼을 자동 번호로만 알아보아 뒤에서 잘못 다룬다.
    with pytest.raises(ValidationError) as error:
        NewTable(
            name="orders",
            label="발주",
            columns=[
                NewColumn(name=ROW_NUMBER, label="Row No", type="text", is_key=True),
                NewColumn(name="name", label="품목", type="text"),
            ],
        )
    assert error.value.errors()[0]["type"] == "bad_table"


def test_another_key_does_not_free_the_automatic_row_number_name() -> None:
    with pytest.raises(ValidationError) as error:
        NewTable(
            name="orders",
            label="발주",
            columns=[
                NewColumn(name="id", label="번호", type="text", is_key=True),
                NewColumn(name=ROW_NUMBER, label="Row No", type="text"),
            ],
        )
    assert error.value.errors()[0]["type"] == "bad_table"


def test_a_table_without_a_key_still_refuses_the_row_number_name() -> None:
    with pytest.raises(ValidationError):
        NewTable(
            name="orders",
            label="발주",
            columns=[NewColumn(name=ROW_NUMBER, label="Row No", type="text")],
        )


def test_a_column_added_to_a_table_cannot_take_the_row_number_name() -> None:
    with pytest.raises(ValidationError) as error:
        AddColumn(
            action="column.add",
            table="orders",
            new=NewColumn(name=ROW_NUMBER, label="Row No", type="text"),
        )
    assert error.value.errors()[0]["type"] == "bad_table"


def test_a_column_added_with_a_program_cannot_take_the_row_number_name() -> None:
    with pytest.raises(ValidationError) as error:
        FeedPlan(
            table="orders",
            mode="append",
            add=(NewColumn(name=ROW_NUMBER, label="Row No", type="text"),),
            columns=[FeedColumn(name="row_no", column=ROW_NUMBER)],
        )
    assert error.value.errors()[0]["type"] == "bad_table"
