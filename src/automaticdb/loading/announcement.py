"""프로그램이 자료의 조각을 보낼 때 먼저 알리는 것의 모양.

타입, 키, 등급은 사람이 표를 확정할 때 보는 제안일 뿐이다. 확정한 표에는 확정한 대로 넣는다.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, model_validator

from automaticdb.access.change import NO_NUL, Name, Strict
from automaticdb.loading.csv_file import MOST_COLUMNS
from automaticdb.loading.plan import Mode, Sensitivity, bad_table
from automaticdb.loading.values import ColumnType
from automaticdb.say import Say

#: 보내는 쪽마다 다르게 부르는 타입의 이름. 길이와 자릿수는 떼고 본다.
_TYPES: dict[str, ColumnType] = {
    "text": "text",
    "varchar": "text",
    "character varying": "text",
    "int": "bigint",
    "integer": "bigint",
    "smallint": "bigint",
    "bigint": "bigint",
    "numeric": "numeric",
    "decimal": "numeric",
    "real": "numeric",
    "float": "numeric",
    "double precision": "numeric",
    "date": "date",
    "timestamp": "timestamp",
    "timestamp without time zone": "timestamp",
    "timestamptz": "timestamptz",
    "timestamp with time zone": "timestamptz",
    "bool": "boolean",
    "boolean": "boolean",
}
_SIZE = re.compile(r"\([0-9]{1,5}(?:, ?[0-9]{1,5})?\)")

#: 주소에 붙은 열쇠처럼 보이는 것. `serviceKey=...`, `"token": "..."`.
_SECRET = re.compile(
    r"(?:key|token|secret|passw(?:or)?d|authorization)[\"']?\s*[=:]\s*[\"']?"
    r"(?:bearer\s+)?[A-Za-z0-9%+/_.-]{16,}",
    re.IGNORECASE,
)

Sha256 = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0, le=2**53)]


def no_secret(text: str) -> str:
    if _SECRET.search(text):
        raise bad_table(
            Say(
                "비밀 키나 토큰으로 보이는 값이 있습니다. 빼고 보내세요.",
                "This looks like it contains a secret key or token. Remove it before sending.",
            )
        )
    return text


def _plain_type(text: str) -> str:
    return _SIZE.sub("", text).strip().lower()


def _known_type(text: str) -> str:
    if _plain_type(text) not in _TYPES:
        raise bad_table(
            Say(
                "알 수 없는 타입입니다. 텍스트로 보내려면 text라고 적으세요.",
                "Unknown type. Use text to send it as text.",
            )
        )
    return text


def kind_of(text: str) -> ColumnType:
    """보내는 쪽이 적은 타입의 이름을 이쪽의 타입으로 바꾼다."""
    return _TYPES[_plain_type(text)]


TypeName = Annotated[str, Field(max_length=60), AfterValidator(_known_type)]
Service = Annotated[str, Field(pattern="^[a-z0-9_-]{1,63}$")]
DatasetName = Annotated[str, Field(pattern="^[A-Za-z0-9_.-]{1,100}$")]
Unused = Annotated[Any, Field(exclude=True)]
#: 적어 두거나 화면에 보여 주는 글.
Note = Annotated[str, Field(max_length=1000, pattern=NO_NUL), AfterValidator(no_secret)]


class AnnouncedColumn(Strict):
    target_column: Name
    source_column: Note
    type: TypeName
    nullable: bool = True
    sensitivity: Sensitivity | None = None
    sensitivity_checked: bool = False
    pii_types: Annotated[
        tuple[Annotated[str, Field(max_length=60, pattern=NO_NUL)], ...], Field(max_length=20)
    ] = ()
    # 받되 쓰지 않고, 적어 두지도 않는다.
    transform: Unused = None
    evidence: Unused = None

    @property
    def kind(self) -> ColumnType:
        return kind_of(self.type)


class Quarantined(Strict):
    """보내는 쪽이 틀렸다고 미리 뺀 행."""

    count: Count = 0
    by_error: Annotated[
        dict[Annotated[str, Field(max_length=100, pattern=NO_NUL)], Count],
        Field(max_length=50, default_factory=dict),
    ]


class AnnouncedTable(Strict):
    target_table: Name
    increment_mode: Literal["append", "upsert", "replace", "watermark"]
    primary_key: Annotated[tuple[Name, ...], Field(max_length=32)] = ()
    upsert_keys: Annotated[tuple[Name, ...], Field(max_length=32)] = ()
    rows_read: Count
    row_count: Count
    columns: Annotated[list[AnnouncedColumn], Field(max_length=MOST_COLUMNS)]
    quarantined: Annotated[Quarantined, Field(default_factory=Quarantined)]
    superseded: Count = 0
    #: 다른 표와 잇는 것은 사람이 화면에서 한다.
    foreign_keys: Annotated[tuple[Any, ...], Field(max_length=0)] = ()
    source_name: Unused = None
    depends_on: Unused = None
    schema_fingerprint: Unused = None

    @property
    def mode(self) -> Mode:
        return "upsert" if self.increment_mode == "watermark" else self.increment_mode

    @property
    def keys(self) -> tuple[str, ...]:
        return self.primary_key or self.upsert_keys

    @model_validator(mode="after")
    def _matches(self) -> Self:
        names = [column.target_column for column in self.columns]
        if len(set(names)) != len(names):
            raise bad_table(Say("이름이 같은 컬럼이 있습니다.", "Two columns have the same name."))
        if not names and self.row_count:
            raise bad_table(
                Say(
                    "행이 있으면 컬럼 정보도 보내야 합니다.",
                    "Columns are required when there are rows.",
                )
            )
        if names and not set(self.primary_key + self.upsert_keys) <= set(names):
            raise bad_table(
                Say("키로 지정한 컬럼이 columns에 없습니다.", "A key column isn't in columns.")
            )
        if self.row_count > self.rows_read:
            raise bad_table(
                Say("보내는 행이 읽은 행보다 많습니다.", "More rows are sent than were read.")
            )
        return self


class Anchor(Strict):
    """보내기 직전에 읽은, 보내는 쪽 기록의 마지막 번호와 해시."""

    log_id: Annotated[str, Field(max_length=200, pattern=NO_NUL)]
    seq: Count
    chain: Annotated[str, Field(max_length=200, pattern=NO_NUL)]
    read_at: AwareDatetime


class Piece(Strict):
    """어느 자료의 어느 조각을 언제 받았는가."""

    service: Service
    service_version: Annotated[str, Field(max_length=100, pattern=NO_NUL)] | None = None
    dataset: DatasetName
    run_id: Annotated[str, Field(pattern="^[A-Za-z0-9_.:-]{1,100}$")]
    piece_no: Annotated[int, Field(ge=1, le=2**31 - 1)]
    slice: Annotated[
        str, Field(min_length=1, max_length=500, pattern=NO_NUL), AfterValidator(no_secret)
    ]
    #: 달력의 끝에 있는 때는 시간대를 바꾸다 넘친다. 그런 자료는 없다.
    collected_at: Annotated[AwareDatetime, Field(ge=datetime(2000, 1, 1, tzinfo=UTC))]
    #: 행을 적은 줄의 해시. 압축하기 전의 것이다.
    content_sha256: Sha256
    anchor: Anchor | None = None


class Announcement(Strict):
    format_version: Literal["1"]
    notes: Annotated[Note, Field(max_length=500)] | None = None
    source: Piece
    tables: Annotated[list[AnnouncedTable], Field(min_length=1, max_length=1)]

    @property
    def table(self) -> AnnouncedTable:
        return self.tables[0]

    def digest(self) -> bytes:
        """내용의 해시. 다시 보낼 때마다 달라질 수 있는 것은 뺀다.

        적지 않은 칸도 뺀다. 그래야 뒤의 판에서 칸을 더해도 앞에 받은 것과 견줄 수 있다.
        """
        told = self.model_dump(
            mode="json",
            exclude_defaults=True,
            exclude={"notes": True, "source": {"anchor", "service_version", "collected_at"}},
        )
        # 시간대만 다르게 적은 같은 때는 같은 것으로 본다.
        told["collected_at"] = _instant(self.source.collected_at)
        text = json.dumps(told, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).digest()


def _instant(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def describe_shape(model: type[BaseModel]) -> dict[str, Any]:
    """본문의 JSON Schema. 다른 문서 안에 넣을 수 있게, 가리키는 것을 그 자리에 풀어 적는다."""
    whole = model.model_json_schema()
    named = whole.pop("$defs")

    def unfold(part: Any) -> Any:
        if isinstance(part, list):
            return [unfold(one) for one in part]
        if not isinstance(part, dict):
            return part
        if "$ref" in part:
            rest = {name: value for name, value in part.items() if name != "$ref"}
            return {**unfold(named[part["$ref"].rsplit("/", 1)[1]]), **rest}
        return {name: unfold(value) for name, value in part.items()}

    return dict(unfold(whole))
