"""웹이 집행에 맡기는 일감의 모양."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from automaticdb.access.change import Change, Label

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
    "second_device_needed",
    "fixed_devices_needed",
    "synced_device",
    "synced_device_in_recovery",
    "too_many_devices",
    "already_registered",
    "no_such_device",
    "last_device",
    "no_such_table",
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
    """기기의 답이 맞으면 적어 둔 변경을 한다. 토큰을 발급하는 것이면 그 해시를 쓴다."""

    kind: Literal["change.confirm"] = "change.confirm"
    account_id: int
    confirmation_id: UUID
    credential: dict[str, Any]
    token_hash: Bytes32


Job = Annotated[
    BeginRegistration | FinishRegistration | ProposeChange | ConfirmChange,
    Field(discriminator="kind"),
]
read_job: TypeAdapter[Job] = TypeAdapter(Job)
