"""브라우저가 보내는 기기의 답. 모양과 크기를 먼저 본다."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from automaticdb.access.change import NO_NUL

Id = Annotated[str, Field(min_length=1, max_length=1400, pattern=NO_NUL)]
Encoded = Annotated[str, Field(min_length=1, max_length=8192, pattern=NO_NUL)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Attestation(_Part):
    clientDataJSON: Encoded
    attestationObject: Annotated[str, Field(min_length=1, max_length=65536, pattern=NO_NUL)]
    transports: Annotated[
        list[Annotated[str, Field(max_length=20, pattern=NO_NUL)]], Field(max_length=10)
    ] = []


class Assertion(_Part):
    clientDataJSON: Encoded
    authenticatorData: Encoded
    signature: Encoded
    userHandle: Annotated[str, Field(max_length=100, pattern=NO_NUL)] | None = None


class NewCredential(_Part):
    """등록할 때의 답."""

    id: Id
    rawId: Id
    type: Literal["public-key"]
    response: Attestation


class SignedCredential(_Part):
    """로그인하거나 다시 확인할 때의 답."""

    id: Id
    rawId: Id
    type: Literal["public-key"]
    response: Assertion
