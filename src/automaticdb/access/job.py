"""웹이 집행에 맡기는 일감의 모양."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from automaticdb.access.change import Change, Label
from automaticdb.loading.plan import FeedChoices, NewTable, SchemaChange

#: 웹이 일감을 넣고 집행을 깨우는 통로.
CHANNEL = "access_job"


#: 집행이 맡은 일을 거절하는 까닭.
Reason = Literal[
    "not_readable",
    "code_not_valid",
    "name_needed",
    "expired",
    "device_not_verified",
    "not_allowed",
    "more_devices_needed",
    "fixed_devices_needed",
    "lasting_devices_needed",
    "synced_device",
    "synced_device_in_recovery",
    "too_many_devices",
    "already_registered",
    "no_such_device",
    "last_device",
    "no_such_table",
    "no_such_column",
    "table_exists",
    "column_exists",
    "table_busy",
    "subject_needed",
    "subject_not_usable",
    "no_such_number_system",
    "values_do_not_fit",
    "history_does_not_fit",
    "type_not_changeable",
    "column_in_use",
    "column_has_values",
    "relation_not_usable",
    "hidden_too_recently",
    "number_key_missing",
    "no_such_row",
    "no_such_feed",
    "feed_changed",
    "feed_asked_again",
    "number_answered",
    "table_not_loadable",
    "columns_needed",
    "keys_needed",
    "groups_not_usable",
    "replace_not_sent",
    "table_taken",
    "extensions_not_running",
    "extension_changed",
]


class _Job(BaseModel):
    # JSON으로 주고받아 UUID가 글자로 오므로, 타입까지 똑같기를 요구하지 않는다.
    model_config = ConfigDict(extra="forbid")


Bytes32 = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class BeginRegistration(_Job):
    """설정 코드로 등록을 시작한다."""

    kind: Literal["registration.begin"] = "registration.begin"
    code_hash: Bytes32
    name: Label | None
    label: Label


class FinishRegistration(_Job):
    """기기의 답을 받아 등록을 마친다. 코드로 시작한 것이면 `account_id`가 없다."""

    kind: Literal["registration.finish"] = "registration.finish"
    registration_id: UUID
    account_id: int | None
    credential: dict[str, Any]


class ProposeChange(_Job):
    """기기로 다시 확인할 변경을 적어 둔다."""

    kind: Literal["change.propose"] = "change.propose"
    account_id: int
    change: Change


class ConfirmChange(_Job):
    """기기의 답이 맞으면 적어 둔 변경을 한다.

    토큰을 발급하는 것이면 그 해시를 쓰고, 가린 번호를 보는 것이면 답을 `answer_key`로 잠근다.
    """

    kind: Literal["change.confirm"] = "change.confirm"
    account_id: int
    confirmation_id: UUID
    credential: dict[str, Any]
    token_hash: Bytes32
    answer_key: Bytes32


class CreateTable(_Job):
    """사람이 확정한 새 표를 만든다. 같은 묶음이 다시 맡기면 이미 만든 것을 돌려준다."""

    kind: Literal["table.create"] = "table.create"
    account_id: int
    batch_id: int
    table: NewTable


class ChangeSchema(_Job):
    """사람이 확정한 대로 업무 표를 바꾼다."""

    kind: Literal["schema.change"] = "schema.change"
    account_id: int
    change: SchemaChange


class ConfirmFeeds(_Job):
    """프로그램이 보내는 자료들을 어디에 넣을지, 사람이 확정한 대로 적는다."""

    kind: Literal["feed.confirm"] = "feed.confirm"
    account_id: int
    choices: FeedChoices


Job = Annotated[
    BeginRegistration
    | FinishRegistration
    | ProposeChange
    | ConfirmChange
    | CreateTable
    | ChangeSchema
    | ConfirmFeeds,
    Field(discriminator="kind"),
]
read_job: TypeAdapter[Job] = TypeAdapter(Job)
