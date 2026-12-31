"""받은 파일이 정해 둔 저장소의 정해 둔 배포 작업에서 나왔는지 확인한다.

PyPI는 파일마다 출처 증명(PEP 740)을 함께 준다. 배포 작업이 GitHub의 신원으로 받은 인증서로 파일의
이름과 해시에 서명하고, 그 기록을 공개 장부(Sigstore)에 남긴 것이다. 서명은 PyPI와 Sigstore의
라이브러리로 확인하고, 인증서에 적힌 것을 모두 이쪽이 아는 값과 견준다.
"""

from __future__ import annotations

from pathlib import Path

from cryptography.x509 import (
    Certificate,
    ExtensionNotFound,
    ObjectIdentifier,
    UnrecognizedExtension,
)
from pydantic import ValidationError
from pypi_attestations import AttestationError, AttestationType, Distribution, Provenance
from sigstore.errors import Error as SigstoreError
from sigstore.errors import TUFError, VerificationError
from sigstore.verify import policy

from automaticdb.extension.known import Extension

_GITHUB = "https://github.com"
#: 배포 환경의 이름이 적히는 자리. 라이브러리가 견주어 주지 않는다.
_ENVIRONMENT = ObjectIdentifier("1.3.6.1.4.1.57264.1.23")
_UTF8_STRING = 0x0C


class NotGenuine(Exception):
    """증명이 없거나, 하나라도 다르다."""


class Unreachable(Exception):
    """확인하는 데 필요한 곳에 닿지 못했다."""


class _Environment:
    def __init__(self, name: str) -> None:
        text = name.encode()
        assert len(text) < 0x80
        self._encoded = bytes([_UTF8_STRING, len(text)]) + text

    def verify(self, cert: Certificate) -> None:
        try:
            found = cert.extensions.get_extension_for_oid(_ENVIRONMENT).value
        except ExtensionNotFound as error:
            raise VerificationError("배포 환경이 적혀 있지 않다") from error
        # 값을 풀어 읽지 않고, 있어야 하는 바이트와 견준다.
        if not isinstance(found, UnrecognizedExtension) or found.value != self._encoded:
            raise VerificationError("배포 환경이 다르다")


def _source(extension: Extension) -> policy.AllOf:
    """인증서에 적혀 있어야 하는 것. 하나라도 비었거나 다르면 거절한다."""
    repository = f"{_GITHUB}/{extension.repository}"
    work = f"{repository}/.github/workflows/{extension.workflow}@{extension.ref}"
    return policy.AllOf(
        [
            policy.OIDCIssuerV2("https://token.actions.githubusercontent.com"),
            # 저장소의 주인이 직접 돌리는 기계는 믿지 않는다.
            policy.OIDCRunnerEnvironment("github-hosted"),
            policy.OIDCSourceRepositoryURI(repository),
            policy.OIDCSourceRepositoryIdentifier(extension.repository_id),
            policy.OIDCSourceRepositoryOwnerIdentifier(extension.owner_id),
            policy.OIDCSourceRepositoryRef(extension.ref),
            policy.OIDCBuildConfigURI(work),
            policy.OIDCBuildSignerURI(work),
            _Environment(extension.environment),
        ]
    )


def check(file: Path, provenance: bytes, extension: Extension, *, offline: bool = False) -> None:
    """`file`이 진짜가 아니면 NotGenuine이 난다.

    `offline`이면 서명을 확인하는 뿌리 열쇠를 새로 받지 않고 라이브러리에 든 것을 쓴다.
    """
    try:
        told = Provenance.model_validate_json(provenance)
        what = Distribution.from_file(file)
    except ValidationError as error:
        raise NotGenuine("읽을 수 없는 증명") from error
    trouble: Exception | None = None
    source = _source(extension)
    for proof in (one for bundle in told.attestation_bundles for one in bundle.attestations):
        try:
            kind, _ = proof.verify(source, what, offline=offline)
        except TUFError as error:
            raise Unreachable(f"서명 확인용 열쇠(tuf-repo-cdn.sigstore.dev): {error}") from error
        except (AttestationError, SigstoreError, ValueError) as error:
            trouble = error
            continue
        if kind == AttestationType.PYPI_PUBLISH_V1:
            return
    raise NotGenuine(str(trouble or "배포할 때의 증명이 없다")) from trouble
