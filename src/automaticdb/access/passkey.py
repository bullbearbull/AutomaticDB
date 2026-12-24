"""기기로 등록하고 확인하는 일(WebAuthn).

등록도 로그인도 재확인도 기기가 본인을 확인한 것(PIN, 지문, 얼굴)만 받는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, options_to_json_dict
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    CredentialDeviceType,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)


class InvalidPasskey(Exception):
    """기기의 답이 맞지 않는다."""


@dataclass(frozen=True)
class Site:
    """등록이 묶이는 이름과 화면의 주소."""

    rp_id: str
    origin: str


def local_site(port: str) -> Site:
    """이 PC에서만 여는 주소."""
    return Site("localhost", f"http://localhost:{port}")


@dataclass(frozen=True)
class Known:
    """등록해 둔 기기를 브라우저에 알릴 때 쓰는 것."""

    credential_id: bytes
    transports: list[str]


@dataclass(frozen=True)
class NewDevice:
    credential_id: bytes
    public_key: bytes
    sign_count: int
    synced: bool
    transports: list[str]


def registration_options(
    site: Site, *, handle: bytes, name: str, challenge: bytes, registered: list[Known]
) -> dict[str, Any]:
    return options_to_json_dict(
        generate_registration_options(
            rp_id=site.rp_id,
            rp_name="AutomaticDB",
            user_id=handle,
            user_name=name,
            challenge=challenge,
            timeout=120_000,
            authenticator_selection=AuthenticatorSelectionCriteria(
                # 로그인할 때 이름을 적지 않도록, 기기가 누구의 것인지 기억하게 한다.
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=_describe(registered),
        )
    )


def assertion_options(site: Site, challenge: bytes, allowed: list[Known]) -> dict[str, Any]:
    """기기에 물을 것. `allowed`가 비어 있으면 어느 기기든 고를 수 있다."""
    return options_to_json_dict(
        generate_authentication_options(
            rp_id=site.rp_id,
            challenge=challenge,
            timeout=120_000,
            allow_credentials=_describe(allowed),
            user_verification=UserVerificationRequirement.REQUIRED,
        )
    )


def verify_registration(site: Site, challenge: bytes, credential: dict[str, Any]) -> NewDevice:
    try:
        answer = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=site.rp_id,
            expected_origin=site.origin,
            require_user_verification=True,
        )
    # 모양이 틀린 답에는 라이브러리가 정해 두지 않은 오류도 난다. 무엇이든 받지 않는다.
    except Exception as error:
        raise InvalidPasskey from error
    known = {t.value for t in AuthenticatorTransport}
    return NewDevice(
        credential_id=answer.credential_id,
        public_key=answer.credential_public_key,
        sign_count=answer.sign_count,
        synced=answer.credential_device_type == CredentialDeviceType.MULTI_DEVICE,
        transports=[t for t in credential["response"].get("transports", []) if t in known],
    )


def credential_id(credential: dict[str, Any]) -> bytes:
    try:
        return base64url_to_bytes(credential["id"])
    except Exception as error:
        raise InvalidPasskey from error


def verify_assertion(
    site: Site, challenge: bytes, credential: dict[str, Any], *, public_key: bytes, sign_count: int
) -> int:
    """맞으면 새 서명 횟수를 돌려준다."""
    try:
        answer = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=site.rp_id,
            expected_origin=site.origin,
            credential_public_key=public_key,
            credential_current_sign_count=sign_count,
            require_user_verification=True,
        )
    except Exception as error:
        raise InvalidPasskey from error
    return answer.new_sign_count


def _describe(devices: list[Known]) -> list[PublicKeyCredentialDescriptor]:
    return [
        PublicKeyCredentialDescriptor(
            id=d.credential_id, transports=[AuthenticatorTransport(t) for t in d.transports]
        )
        for d in devices
    ]
