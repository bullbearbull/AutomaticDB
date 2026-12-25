"""가린 번호의 원래 값을 잠그고 연다.

웹은 공개된 쪽의 열쇠만 받아 잠그기만 한다. 여는 쪽은 집행만 갖고, DB에도 두지 않는다. 묶음마다
열쇠를 새로 만들어 값을 잠그고, 그 열쇠를 다시 잠가 둔다.
"""

from __future__ import annotations

import hashlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from cryptography.hazmat.primitives.hpke import AEAD, KDF, KEM, Suite

_SUITE = Suite(KEM.X25519, KDF.HKDF_SHA256, AEAD.AES_256_GCM)
#: 다른 곳에 쓴 것을 여기로 옮겨 와 열 수 없게 한다.
_FOR_BATCH = b"automaticdb/number/batch/1"
_FOR_ANSWER = b"automaticdb/number/answer/1"


class CannotOpen(Exception):
    """열쇠가 맞지 않거나 잠근 뒤에 바뀌었다."""


def new_private_key() -> bytes:
    return X25519PrivateKey.generate().private_bytes_raw()


def public_part(private: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private).public_key().public_bytes_raw()


def key_name(public: bytes) -> str:
    """열쇠를 가리키는 이름. 이름에서 열쇠를 알아낼 수 없다."""
    return hashlib.sha256(public).hexdigest()[:16]


def _wrap(text: bytes, public: bytes, purpose: bytes) -> bytes:
    return _SUITE.encrypt(text, X25519PublicKey.from_public_bytes(public), info=purpose)


def _unwrap(wrapped: bytes, private: bytes, purpose: bytes) -> bytes:
    try:
        return _SUITE.decrypt(wrapped, X25519PrivateKey.from_private_bytes(private), info=purpose)
    except (InvalidTag, ValueError) as error:
        raise CannotOpen from error


class BatchSeal:
    """묶음 하나의 값을 잠근다. 만든 열쇠는 잠근 채로만 남긴다."""

    def __init__(self, public: bytes) -> None:
        key = AESSIV.generate_key(512)
        self.wrapped = _wrap(key, public, _FOR_BATCH)
        self._cipher = AESSIV(key)

    def seal(self, text: str) -> bytes:
        # 같은 묶음의 같은 값은 같게 잠긴다. 파일 안에서 똑같은 행이 겹쳤는지 견주는 데 쓴다.
        return self._cipher.encrypt(text.encode(), None)


class BatchOpener:
    """묶음 하나의 값을 연다."""

    def __init__(self, wrapped: bytes, private: bytes) -> None:
        self._cipher = AESSIV(_unwrap(wrapped, private, _FOR_BATCH))

    def open(self, sealed: bytes) -> str:
        try:
            return self._cipher.decrypt(sealed, None).decode()
        except InvalidTag as error:
            raise CannotOpen from error


def seal_answer(text: str, public: bytes) -> bytes:
    """집행이 연 값을 웹에 돌려줄 때 잠근다. DB에 적는 일감의 답에 원래 값이 남지 않는다."""
    return _wrap(text.encode(), public, _FOR_ANSWER)


def open_answer(sealed: bytes, private: bytes) -> str:
    return _unwrap(sealed, private, _FOR_ANSWER).decode()
