"""시험용 기기. 진짜 보안 키나 패스키가 하는 서명을 그대로 흉내 낸다."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import Any

import cbor2
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

_PRESENT, _VERIFIED, _CAN_SYNC, _SYNCED, _HAS_KEY = 0x01, 0x04, 0x08, 0x10, 0x40


@dataclass
class Device:
    origin: str
    synced: bool = False
    #: PIN이나 지문으로 본인을 확인했다고 답하는가.
    verifies: bool = True
    rp_id: str = "localhost"
    counter: int = 0
    handle: bytes = b""
    credential_id: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )

    def _authenticator_data(self, *, new: bool = False) -> bytes:
        self.counter += 1
        flags = _PRESENT
        flags |= _VERIFIED if self.verifies else 0
        flags |= _CAN_SYNC | _SYNCED if self.synced else 0
        flags |= _HAS_KEY if new else 0
        data = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags])
        return data + self.counter.to_bytes(4, "big")

    def _client_data(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin}).encode()

    def _wrap(self, **response: Any) -> dict[str, Any]:
        name = bytes_to_base64url(self.credential_id)
        packed = {k: bytes_to_base64url(v) for k, v in response.items() if isinstance(v, bytes)}
        return {
            "id": name,
            "rawId": name,
            "type": "public-key",
            "response": {**response, **packed},
        }

    def register(self, options: dict[str, Any]) -> dict[str, Any]:
        self.handle = base64url_to_bytes(options["user"]["id"])
        point = self.key.public_key().public_numbers()
        public_key = {
            1: 2,
            3: -7,
            -1: 1,
            -2: point.x.to_bytes(32, "big"),
            -3: point.y.to_bytes(32, "big"),
        }
        data = self._authenticator_data(new=True) + bytes(16)
        data += len(self.credential_id).to_bytes(2, "big") + self.credential_id
        data += cbor2.dumps(public_key)
        return self._wrap(
            clientDataJSON=self._client_data("webauthn.create", options["challenge"]),
            attestationObject=cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}),
            transports=["internal"],
        )

    def sign(self, options: dict[str, Any]) -> dict[str, Any]:
        client_data = self._client_data("webauthn.get", options["challenge"])
        data = self._authenticator_data()
        signed = data + hashlib.sha256(client_data).digest()
        return self._wrap(
            clientDataJSON=client_data,
            authenticatorData=data,
            signature=self.key.sign(signed, ec.ECDSA(SHA256())),
            userHandle=self.handle,
        )
