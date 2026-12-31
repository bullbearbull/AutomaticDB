"""사람이 확정하는 것의 모양. 새 표, 파일의 어느 열을 어디에 넣는가, 표를 바꾸는 일.

웹이 받을 때 한 번, 집행이 가져갈 때 한 번 본다. SQL은 받지 않는다.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import AfterValidator, AwareDatetime, Field, TypeAdapter, model_validator
from pydantic_core import PydanticCustomError

from automaticdb.access.change import NO_NUL, Label, Name, Strict
from automaticdb.loading.csv_file import LONGEST_TITLE, MOST_COLUMNS, Delimiter
from automaticdb.loading.numbers import WHOLE, Replacement, look
from automaticdb.loading.values import ColumnType
from automaticdb.say import Say

#: 규칙에 맞지 않는 표라는 오류. 문구를 그대로 보여 준다.
BAD_TABLE = "bad_table"

Sensitivity = Literal["L0", "L1", "L2", "L3"]
Mode = Literal["append", "upsert", "replace"]
#: 사람, 보내는 쪽, 같은 프로그램의 앞선 자료, 값을 훑은 규칙, 이 컴퓨터의 AI.
Judge = Literal["person", "sender", "known", "rule", "ai"]


def _usable(text: str) -> str:
    text = text.strip()
    if any(not char.isprintable() and char != "\n" for char in text):
        raise PydanticCustomError("unusable_name", "쓸 수 없는 글자")
    return text


Text = Annotated[str, Field(max_length=1000, pattern=NO_NUL), AfterValidator(_usable)]
Unit = Annotated[str, Field(max_length=30, pattern=NO_NUL), AfterValidator(_usable)]
#: 한 줄에 담긴 것. 공시 한 건, 직원 한 명처럼 적는다. 비어 있으면 아직 아무도 적지 않았다.
RowMeaning = Annotated[str, Field(max_length=60, pattern=NO_NUL), AfterValidator(_usable)]
SystemId = Annotated[str, Field(pattern="^sk_[0-9a-f]{32}$")]

#: 자료를 한 번에 이만큼까지 확정한다. 확정하지 않은 새 자료를 받는 수와 같다.
MOST_TOGETHER = 200

#: 이만큼부터는 개인정보다.
PERSONAL = ("L2", "L3")


def bad_table(message: Say) -> PydanticCustomError:
    # 문구에 받은 값을 섞지 않는다.
    return PydanticCustomError(
        BAD_TABLE, "{message}", {"message": message.ko, "in_english": message.en}
    )


class Subject(Strict):
    """누구의 정보인가."""

    #: 가리키는 컬럼이 있다, 사람의 정보가 없다, 사람의 정보는 있지만 가리키는 컬럼이 없다.
    answer: Literal["column", "nobody", "no_column"]
    column: Name | None = None
    #: 이미 있는 번호의 체계. 없으면 새로 만든다.
    system_id: SystemId | None = None

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if (self.answer == "column") != (self.column is not None):
            raise bad_table(
                Say(
                    "개인을 구분하는 컬럼을 선택하세요.",
                    "Choose the column that says whose data it is.",
                )
            )
        if self.answer != "column" and self.system_id is not None:
            raise bad_table(
                Say(
                    "번호 종류는 컬럼을 선택했을 때만 정할 수 있습니다.",
                    "Kind of ID can be set only when a column is chosen.",
                )
            )
        return self


class NewColumn(Strict):
    name: Name
    label: Label
    description: Text = ""
    unit: Unit | None = None
    type: ColumnType
    is_key: bool = False
    #: 비면 안 되는가. 기본 키는 늘 그렇다.
    required: bool = False
    #: 비어 있으면 아직 아무도 보지 않았다.
    sensitivity: Sensitivity | None = None
    replacement: Replacement | None = None
    #: 등급과 번호를 누가 정했는가. 먼저 골라 둔 것을 사람이 고치지 않았으면 사람이 본 것이 아니다.
    judged_by: Judge = "person"

    @property
    def seals(self) -> bool:
        return self.replacement in WHOLE or self.replacement == "inside"

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if self.seals and self.type != "text":
            raise bad_table(
                Say(
                    "번호를 가리는 컬럼은 텍스트 타입이어야 합니다.",
                    "A masked column must be text.",
                )
            )
        if self.seals and self.is_key:
            raise bad_table(
                Say(
                    "가리는 번호는 키로 사용할 수 없습니다. 사번이나 고객 번호를 선택하세요.",
                    "A masked number can't be a key. Use an employee or customer number instead.",
                )
            )
        if self.is_key and self.type == "boolean":
            raise bad_table(
                Say(
                    "참/거짓 컬럼은 키로 사용할 수 없습니다.", "A true/false column can't be a key."
                )
            )
        return self

    @property
    def level(self) -> Sensitivity:
        return "L3" if self.seals else self.sensitivity or "L0"

    @property
    def status(self) -> str:
        if self.judged_by != "person":
            return "not_found" if self.level == "L0" else "detected"
        return "confirmed" if self.seals or self.sensitivity else "unreviewed"


#: 기본 키가 없는 표에 붙이는 번호.
ROW_NUMBER = "row_no"


def _row_number_reserved() -> PydanticCustomError:
    """자동으로 붙이는 번호의 이름은 사람이 컬럼에 쓸 수 없다."""
    return bad_table(
        Say(
            f"{ROW_NUMBER}는 자동으로 붙이는 번호의 이름입니다. 다른 이름을 입력하세요.",
            f"{ROW_NUMBER} is the name of the automatic row number. Use a different name.",
        )
    )


class NewTable(Strict):
    name: Name
    label: Label
    row_meaning: RowMeaning = ""
    description: Text = ""
    columns: Annotated[list[NewColumn], Field(min_length=1, max_length=MOST_COLUMNS)]
    subject: Subject | None = None

    @model_validator(mode="after")
    def _matches(self) -> Self:
        names = [column.name for column in self.columns]
        if len(set(names)) != len(names):
            raise bad_table(Say("이름이 같은 컬럼이 있습니다.", "Two columns have the same name."))
        if ROW_NUMBER in names:
            raise _row_number_reserved()
        self._check_subject()
        return self

    def _check_subject(self) -> None:
        # 답이 없어도 된다. 개인정보인 컬럼이 있으면, 알려 주는 컬럼이 없다고 적는다.
        if self.subject is not None and self.subject.column is not None:
            chosen = next((c for c in self.columns if c.name == self.subject.column), None)
            if chosen is None or chosen.seals:
                raise bad_table(
                    Say(
                        "개인을 구분하는 컬럼은 번호를 가리지 않는 컬럼이어야 합니다.",
                        "The column that says whose data it is can't be masked.",
                    )
                )


class Source(Strict):
    name: Label
    sha256: Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class Reading(Strict):
    """파일을 칸으로 나누는 방법. 사람이 고른다."""

    delimiter: Delimiter
    #: 끝에 넘친 칸이 비어 있으면 버린다.
    drop_empty_tail: bool = False
    #: 모자란 칸은 빈 값으로 본다.
    fill_short: bool = False


def _is_title(text: str) -> str:
    if look(text) is not None:
        raise bad_table(
            Say(
                "제목에 주민등록번호나 카드번호로 보이는 값이 있습니다. 첫 줄이 제목인지 "
                "확인하세요.",
                "A title looks like an ID or card number. Check that the first line is the header.",
            )
        )
    return text


class FileColumn(Strict):
    """파일의 열 하나를 넣을 곳."""

    index: Annotated[int, Field(ge=0, lt=MOST_COLUMNS)]
    #: 파일에 적힌 제목. 다음 파일의 열을 이것으로 맞춘다.
    title: Annotated[
        str, Field(max_length=LONGEST_TITLE, pattern=NO_NUL), AfterValidator(_is_title)
    ]
    #: 비어 있으면 넣지 않는다.
    column: Name | None


class LoadPlan(Strict):
    source: Source
    reading: Reading
    table: Name
    new_table: NewTable | None = None
    mode: Mode
    columns: Annotated[list[FileColumn], Field(min_length=1, max_length=MOST_COLUMNS)]

    @model_validator(mode="after")
    def _matches(self) -> Self:
        indexes = [c.index for c in self.columns]
        names = [c.column for c in self.columns if c.column is not None]
        if len(set(indexes)) != len(indexes) or len(set(names)) != len(names):
            raise bad_table(
                Say("같은 컬럼을 두 번 선택했습니다.", "The same column is chosen twice.")
            )
        if not names:
            raise bad_table(
                Say("저장할 컬럼을 하나 이상 선택하세요.", "Choose at least one column to save.")
            )
        if self.new_table is not None and (
            self.new_table.name != self.table
            or not set(names) <= {c.name for c in self.new_table.columns}
        ):
            raise bad_table(
                Say(
                    "새 표의 이름이나 컬럼이 저장할 곳과 맞지 않습니다.",
                    "The new table's name or columns don't match where the data goes.",
                )
            )
        return self


class FeedColumn(Strict):
    """프로그램이 보내는 컬럼 하나를 넣을 곳."""

    #: 보내는 쪽이 부르는 이름.
    name: Name
    #: 비어 있으면 넣지 않는다.
    column: Name | None
    #: 이미 있는 컬럼의 번호를 어떻게 할지 함께 정한다. 비어 있으면 그대로 둔다.
    replacement: Replacement | None = None


class FeedPlan(Strict):
    """프로그램이 되풀이해 보내는 자료를 어디에 어떻게 넣는가."""

    table: Name
    new_table: NewTable | None = None
    #: 이미 있는 표에 더할 컬럼.
    add: Annotated[tuple[NewColumn, ...], Field(max_length=MOST_COLUMNS, strict=False)] = ()
    mode: Mode
    #: 통째로 바꿀 때 묶음을 가르는 컬럼. 보내는 쪽이 부르는 이름이다.
    group_by: Annotated[tuple[Name, ...], Field(max_length=32, strict=False)] = ()
    #: 새로 낼 때마다 모든 행에서 달라지는 컬럼. 없어지는 행을 셀 때 보지 않는다.
    renewed: Annotated[tuple[Name, ...], Field(max_length=MOST_COLUMNS, strict=False)] = ()
    columns: Annotated[list[FeedColumn], Field(min_length=1, max_length=MOST_COLUMNS)]

    @model_validator(mode="after")
    def _matches(self) -> Self:
        names = [c.name for c in self.columns]
        places = [c.column for c in self.columns if c.column is not None]
        added = [c.name for c in self.add]
        if any(len(set(some)) != len(some) for some in (names, places, added)):
            raise bad_table(
                Say("같은 컬럼을 두 번 선택했습니다.", "The same column is chosen twice.")
            )
        if not places:
            raise bad_table(
                Say("저장할 컬럼을 하나 이상 선택하세요.", "Choose at least one column to save.")
            )
        if any(c.is_key or c.required for c in self.add):
            raise bad_table(
                Say(
                    "이미 있는 표에는 빈 값을 허용하는 컬럼만 추가할 수 있습니다.",
                    "Only columns that allow empty values can be added to an existing table.",
                )
            )
        if ROW_NUMBER in added:
            raise _row_number_reserved()
        if not set(added) <= set(places):
            raise bad_table(
                Say(
                    "추가하는 컬럼마다 저장할 데이터를 선택하세요.",
                    "Choose the data for each column you add.",
                )
            )
        if (self.mode == "replace") != bool(self.group_by):
            raise bad_table(
                Say(
                    "그룹을 나누는 컬럼은 '그룹별 교체'일 때만, 하나 이상 지정합니다.",
                    "Set grouping columns only with Replace by group. At least one is needed.",
                )
            )
        taken = {c.name for c in self.columns if c.column is not None}
        if not set(self.group_by) <= taken:
            raise bad_table(
                Say(
                    "그룹을 나누는 컬럼은 모두 저장해야 합니다.",
                    "Every grouping column has to be saved.",
                )
            )
        if self.renewed and (
            self.mode != "replace" or not set(self.renewed) <= taken - set(self.group_by)
        ):
            raise bad_table(
                Say(
                    "비교에서 제외할 컬럼은 '그룹별 교체'일 때만, 저장하는 컬럼 중에서 선택합니다. "
                    "그룹을 나누는 컬럼은 선택할 수 없습니다.",
                    "Leave columns out of the comparison only with Replace by group, choosing "
                    "from the columns being saved. Grouping columns can't be chosen.",
                )
            )
        answered = {c.column for c in self.columns if c.replacement is not None}
        if answered and (self.new_table is not None or not answered <= set(places) - set(added)):
            raise bad_table(
                Say(
                    "새 컬럼의 번호 처리 방법은 새 컬럼을 추가하는 곳에서 정합니다.",
                    "Set how numbers are handled for a new column where you add it.",
                )
            )
        if self.new_table is not None:
            made = {c.name: c for c in self.new_table.columns}
            if self.add or self.new_table.name != self.table or set(places) != set(made):
                raise bad_table(
                    Say(
                        "새 표의 이름이나 컬럼이 저장할 곳과 맞지 않습니다.",
                        "The new table's name or columns don't match where the data goes.",
                    )
                )
        return self


class FeedChoice(Strict):
    """자료 하나와, 그것을 어디에 어떻게 넣을지 정한 것."""

    feed_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    #: 목록에서 본, 마지막으로 확정한 때. 그 뒤에 다시 확정했으면 모르고 덮지 않는다.
    confirmed_at: Annotated[AwareDatetime, Field(strict=False)] | None
    #: 목록에서 본, 마지막으로 물은 때. 그 뒤에 온 것이 채워 둔 값을 바꿨을 수 있다.
    proposed_at: Annotated[AwareDatetime, Field(strict=False)] | None
    #: 목록에서 본, 프로그램이 설명을 마지막으로 바꾼 때. 사람은 그 설명을 보고 답한다.
    described_at: Annotated[AwareDatetime, Field(strict=False)] | None
    plan: FeedPlan


class FeedChoices(Strict):
    """함께 확정하는 자료들. 모두 되거나, 하나도 되지 않는다."""

    feeds: Annotated[list[FeedChoice], Field(min_length=1, max_length=MOST_TOGETHER)]

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if len({one.feed_id for one in self.feeds}) != len(self.feeds):
            raise bad_table(Say("같은 데이터가 두 번 있습니다.", "The same dataset appears twice."))
        return self


class _TableChange(Strict):
    table: Name


class _ColumnChange(_TableChange):
    column: Name


class DescribeTable(_TableChange):
    action: Literal["table.describe"]
    label: Label
    row_meaning: RowMeaning
    description: Text


class RenameTable(_TableChange):
    action: Literal["table.rename"]
    to: Name


class RestoreTable(_TableChange):
    action: Literal["table.restore"]


class SetSubject(_TableChange):
    action: Literal["table.subject"]
    subject: Subject


class DescribeColumn(_ColumnChange):
    action: Literal["column.describe"]
    label: Label
    description: Text
    unit: Unit | None
    sensitivity: Sensitivity


class AddColumn(_TableChange):
    """빈 값을 허락하는 컬럼을 더한다."""

    action: Literal["column.add"]
    new: NewColumn

    @model_validator(mode="after")
    def _optional(self) -> Self:
        if self.new.is_key or self.new.required:
            raise bad_table(
                Say(
                    "이미 있는 표에는 빈 값을 허용하는 컬럼만 추가할 수 있습니다.",
                    "Only columns that allow empty values can be added to an existing table.",
                )
            )
        if self.new.name == ROW_NUMBER:
            raise _row_number_reserved()
        return self


class RenameColumn(_ColumnChange):
    action: Literal["column.rename"]
    to: Name


class ChangeType(_ColumnChange):
    action: Literal["column.type"]
    type: ColumnType


class SetReplacement(_ColumnChange):
    """받을 때 번호를 어떻게 가릴지 정한다."""

    action: Literal["column.replacement"]
    replacement: Replacement


class SetRelation(_ColumnChange):
    """다른 표의 기본 키를 가리킨다. 비우면 잇지 않는다."""

    action: Literal["column.relation"]
    to_table: Name | None


class RestoreColumn(_ColumnChange):
    action: Literal["column.restore"]


SchemaChange = Annotated[
    DescribeTable
    | RenameTable
    | RestoreTable
    | SetSubject
    | DescribeColumn
    | AddColumn
    | RenameColumn
    | ChangeType
    | SetReplacement
    | SetRelation
    | RestoreColumn,
    Field(discriminator="action"),
]
read_schema_change: TypeAdapter[SchemaChange] = TypeAdapter(SchemaChange)
