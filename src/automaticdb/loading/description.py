"""프로그램이 데이터의 이름과 뜻을 미리 알리는 것의 모양.

사람이 확정하기 전에 채워 둘 값일 뿐이다. 받는 방법과 키는 조각마다 알리므로 여기에는 없다.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from automaticdb.access.change import Label, Name, Strict
from automaticdb.loading.announcement import DatasetName, Service, TypeName, kind_of, no_secret
from automaticdb.loading.csv_file import MOST_COLUMNS
from automaticdb.loading.numbers import Replacement, look
from automaticdb.loading.plan import (
    MOST_TOGETHER,
    RowMeaning,
    Sensitivity,
    Text,
    Unit,
    bad_table,
)
from automaticdb.loading.values import ColumnType
from automaticdb.say import Say


def _showable(text: str) -> str:
    """설명은 화면과 표의 설정에 그대로 남는다. 비밀 키와 개인의 번호를 받지 않는다."""
    if look(text) is not None:
        raise bad_table(
            Say(
                "주민등록번호나 카드번호로 보이는 값이 있습니다. 빼고 보내세요.",
                "This looks like it contains an ID or card number. Remove it before sending.",
            )
        )
    return no_secret(text)


_Shown = AfterValidator(_showable)


class DescribedColumn(Strict):
    #: 보내는 쪽이 부르는 이름. 조각의 `target_column`과 같다.
    name: Name
    label: Annotated[Label, _Shown] | None = None
    description: Annotated[Text, _Shown] = ""
    unit: Annotated[Unit, _Shown] | None = None
    type: TypeName | None = None
    sensitivity: Sensitivity | None = None
    #: 주민등록번호 같은 번호를 어떻게 할지. `keep`은 그런 번호가 아니라는 뜻이다.
    replacement: Replacement | None = None
    #: 그런 번호가 아닌 까닭. 사람이 이것을 보고 답한다.
    reason: Annotated[Text, _Shown] | None = None

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if (self.replacement == "keep") != bool(self.reason):
            raise bad_table(
                Say(
                    "reason은 replacement가 keep일 때만, 반드시 적습니다.",
                    "reason is required with replacement keep, and only then.",
                )
            )
        return self

    @property
    def kind(self) -> ColumnType | None:
        return kind_of(self.type) if self.type is not None else None


class DescribedDataset(Strict):
    dataset: DatasetName
    #: 프로그램이 부르는 표의 이름. 조각의 `target_table`과 같다.
    target: Name
    label: Annotated[Label, _Shown] | None = None
    row_meaning: Annotated[RowMeaning, _Shown] = ""
    description: Annotated[Text, _Shown] = ""
    #: 그룹별로 교체할 때, 새로 보낼 때마다 모든 행에서 달라져 비교에서 뺄 컬럼.
    renewed: Annotated[tuple[Name, ...], Field(max_length=MOST_COLUMNS)] = ()
    columns: Annotated[tuple[DescribedColumn, ...], Field(max_length=MOST_COLUMNS)] = ()

    @model_validator(mode="after")
    def _matches(self) -> Self:
        names = [column.name for column in self.columns]
        if len(set(names)) != len(names):
            raise bad_table(Say("이름이 같은 컬럼이 있습니다.", "Two columns have the same name."))
        if not set(self.renewed) <= set(names):
            raise bad_table(
                Say(
                    "renewed에 적은 컬럼이 columns에 없습니다.",
                    "A column in renewed isn't in columns.",
                )
            )
        return self


class Description(Strict):
    format_version: Literal["1"]
    service: Service
    datasets: Annotated[list[DescribedDataset], Field(min_length=1, max_length=MOST_TOGETHER)]

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if len({(one.dataset, one.target) for one in self.datasets}) != len(self.datasets):
            raise bad_table(Say("같은 데이터가 두 번 있습니다.", "The same dataset appears twice."))
        return self


def to_keep(told: DescribedDataset) -> dict[str, Any]:
    """적어 둘 것. 적지 않은 칸은 빼고, 타입은 이쪽의 이름으로 바꾼다."""
    kept = told.model_dump(mode="json", exclude_defaults=True, exclude={"dataset", "target"})
    for column, one in zip(told.columns, kept.get("columns", []), strict=True):
        if column.kind is not None:
            one["type"] = column.kind
    return kept
