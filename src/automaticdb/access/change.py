"""기기로 다시 확인하고 나서 하는 변경의 모양.

웹이 받을 때 한 번, 집행이 가져갈 때 한 번 본다.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)
from pydantic_core import PydanticCustomError

from automaticdb.access import limits

#: DB에 글자로 적을 수 없는 NUL을 받지 않는다.
NO_NUL = r"^[^\x00]*$"
#: 이름에 쓸 수 없는 글자가 있다는 오류.
UNUSABLE_NAME = "unusable_name"


def _plain(text: str) -> str:
    """화면과 터미널에 그대로 띄울 이름. 줄바꿈과 제어 문자를 받지 않는다."""
    text = text.strip()
    if not text or not text.isprintable():
        raise PydanticCustomError(UNUSABLE_NAME, "쓸 수 없는 이름")
    return text


Label = Annotated[str, Field(max_length=60), AfterValidator(_plain)]
#: 표와 컬럼의 이름.
Name = Annotated[str, Field(max_length=63, pattern="^[a-z][a-z0-9_]*$")]
_NAME = re.compile("[a-z][a-z0-9_]{0,62}")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AddDevice(Strict):
    """기기를 하나 더 등록한다."""

    action: Literal["device.add"]
    #: 새 기기의 이름.
    label: Label


class RemoveDevice(Strict):
    """기기를 지운다. 그 기기로 켠 로그인도 끊긴다."""

    action: Literal["device.remove"]
    device_id: int


class IssueToken(Strict):
    """프로그램이 쓸 토큰을 발급한다."""

    action: Literal["token.issue"]
    label: Label
    #: 조회만 하거나 넣기만 한다. 한 토큰이 둘을 함께 하지 못한다.
    abilities: Annotated[list[Literal["data:read", "data:load"]], Field(min_length=1, max_length=1)]
    #: 표를 하나 이상 적거나 "모든 표"를 직접 고른다. 둘 다 비우거나 둘 다 고를 수 없다.
    #: 넣는 토큰이면 프로그램이 부를 이름을 적는다. 아직 없는 표도 된다.
    tables: Annotated[
        list[Annotated[str, Field(max_length=63, pattern=NO_NUL)]], Field(max_length=1000)
    ] = []
    all_tables: bool = False
    days: Literal[1, 7, 30, 90, 365] = 90
    max_rows: Annotated[int, Field(ge=1, le=1000)] = 1000
    calls_per_minute: Annotated[int, Field(ge=1, le=600)] = 60
    calls_per_day: Annotated[int, Field(ge=1, le=1_000_000)] = 10_000

    @model_validator(mode="after")
    def _chosen(self) -> Self:
        if self.all_tables == bool(self.tables) or len(set(self.tables)) != len(self.tables):
            raise ValueError("표를 고르거나 모든 표를 고른다")
        if self.loads and (self.all_tables or not all(map(_NAME.fullmatch, self.tables))):
            raise ValueError("넣을 표의 이름을 하나하나 적는다")
        return self

    @property
    def loads(self) -> bool:
        return self.abilities == ["data:load"]


class SetLoginPolicy(Strict):
    """여러 기기로 동기화되는 패스키를 받을지 정한다."""

    action: Literal["login_policy.set"]
    synced_devices: Literal["allowed", "restricted"]


class SetChangeDevices(Strict):
    """되돌리기 어려운 변경에 필요한 기기의 수를 정한다."""

    action: Literal["change_devices.set"]
    devices: Annotated[int, Field(ge=1, le=limits.MOST_DEVICES)]


class HideOrDrop(Strict):
    """표나 컬럼을 숨기거나, 숨긴 지 오래된 것을 지운다."""

    action: Literal["schema.hide", "schema.drop"]
    table: Name
    #: 비어 있으면 표 전체.
    column: Name | None = None


class RevealNumbers(Strict):
    """가려 둔 번호의 원래 값을 본다."""

    action: Literal["number.reveal"]
    table: Name
    column: Name
    #: 볼 행마다, 줄을 구분하는 값을 키의 차례대로.
    rows: Annotated[
        list[
            Annotated[
                list[Annotated[str, Field(max_length=1000, pattern=NO_NUL)]],
                Field(min_length=1, max_length=32),
            ]
        ],
        Field(min_length=1, max_length=100),
    ]


#: 설치할 수 있는 확장. `extension/known.py`에 적은 것과 같다.
ExtensionKey = Literal["etl"]
_Version = Annotated[str, Field(max_length=64, pattern=r"^[0-9][0-9A-Za-z.!+]*$")]


class InstallExtension(Strict):
    """출처를 확인해 둔 확장을 설치하거나 새 버전으로 바꾼다. 받은 프로그램이 이 PC에서 돈다."""

    action: Literal["extension.install"]
    extension: ExtensionKey
    version: _Version
    #: 화면에서 본 바로 그 파일.
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class GoBackExtension(Strict):
    """확장을 바로 앞에 쓰던 버전으로 되돌린다."""

    action: Literal["extension.go_back"]
    extension: ExtensionKey
    version: _Version


class RemoveExtension(Strict):
    """확장을 지운다."""

    action: Literal["extension.remove"]
    extension: ExtensionKey
    #: 확장이 저장한 자료도 지운다.
    forget: bool


Change = Annotated[
    AddDevice
    | RemoveDevice
    | IssueToken
    | SetLoginPolicy
    | SetChangeDevices
    | HideOrDrop
    | RevealNumbers
    | InstallExtension
    | GoBackExtension
    | RemoveExtension,
    Field(discriminator="action"),
]
read_change: TypeAdapter[Change] = TypeAdapter(Change)
