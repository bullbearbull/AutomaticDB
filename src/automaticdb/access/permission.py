"""사람의 권한과 토큰이 할 수 있는 일. 쓰는 기능을 만들 때 하나씩 더한다."""

from __future__ import annotations

DATA_READ = "data:read"
TOKEN_ISSUE = "token:issue"
SETTINGS_MANAGE = "settings:manage"

#: 역할은 권한의 묶음이다.
ROLES: dict[str, frozenset[str]] = {
    "admin": frozenset({DATA_READ, TOKEN_ISSUE, SETTINGS_MANAGE}),
    "editor": frozenset({DATA_READ, TOKEN_ISSUE}),
    "viewer": frozenset({DATA_READ}),
}
