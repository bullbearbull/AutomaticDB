"""한 번만 보여 주는 비밀 값. DB에는 해시만 둔다.

모두 이쪽이 만든 난수라서 짐작할 수 없다. 그래서 느린 해시를 쓰지 않는다.
"""

from __future__ import annotations

import hashlib
import secrets

TOKEN_PREFIX = "adb_"

#: 헷갈리는 글자(I, L, O, U)를 뺀 32자.
_LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_LENGTH = 16


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def new_token() -> str:
    return TOKEN_PREFIX + new_secret()


def digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()


def new_setup_code() -> str:
    """사람이 옮겨 적는 코드. 80비트를 넷씩 끊어 적는다."""
    letters = "".join(secrets.choice(_LETTERS) for _ in range(_CODE_LENGTH))
    return "-".join(letters[i : i + 4] for i in range(0, _CODE_LENGTH, 4))


def setup_code_digest(text: str) -> bytes:
    """옮겨 적으면서 달라진 것(소문자, 빈칸, 비슷한 글자)을 바로잡고 해시를 낸다."""
    plain = "".join(c for c in text.upper() if c not in "- \t")
    return digest(plain.replace("O", "0").replace("I", "1").replace("L", "1"))
