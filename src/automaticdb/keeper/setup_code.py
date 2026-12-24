"""첫 관리자를 등록하거나 기기를 모두 잃은 관리자를 되살릴 코드를 낸다.

집행 계정으로 도는 별도의 프로세스다. 이 PC에서 명령을 칠 수 있는 사람만 코드를 볼 수 있다.
"""

from __future__ import annotations

import sys

import psycopg

from automaticdb.access import limits
from automaticdb.access.secret import new_setup_code, setup_code_digest
from automaticdb.keeper.database import connect
from automaticdb.layout import Layout


def command(layout: Layout, *, recover: bool) -> list[str]:
    """이 일을 할 프로세스의 명령."""
    kind = "recover" if recover else "first"
    return [sys.executable, "-m", "automaticdb.keeper.setup_code", str(layout.socket), kind]


def _issue(conn: psycopg.Connection, *, recover: bool) -> str | None:
    """코드를 내고, 앞서 낸 것은 못 쓰게 한다. 낼 수 없으면 None."""
    with conn.transaction():
        admin = conn.execute(
            "SELECT account_id FROM access.account WHERE role = 'admin' AND active"
            " ORDER BY account_id LIMIT 1"
        ).fetchone()
        if (admin is not None) != recover:
            return None
        code = new_setup_code()
        conn.execute("DELETE FROM access.invitation")
        conn.execute(
            "INSERT INTO access.invitation (code_hash, recovers, expires_at)"
            " VALUES (%s, %s, now() + %s)",
            [setup_code_digest(code), admin[0] if admin else None, limits.SETUP_CODE],
        )
    return code


def main() -> int:
    folder, kind = sys.argv[1:]
    recover = kind == "recover"
    try:
        with connect(folder) as conn:
            code = _issue(conn, recover=recover)
    except psycopg.OperationalError:
        print("DB에 붙지 못했습니다. `automaticdb start`로 먼저 켜세요.", file=sys.stderr)
        return 1
    if code is None:
        print(
            "아직 등록한 사람이 없습니다. --recover를 빼고 실행하세요."
            if recover
            else "이미 등록한 사람이 있습니다. 화면에서 로그인하세요.\n"
            "기기를 모두 잃었으면 `automaticdb setup-code --recover`를 실행하세요.",
            file=sys.stderr,
        )
        return 1
    print(f"설정 코드: {code}")
    print(f"{limits.SETUP_CODE.seconds // 60}분 안에 한 번만 쓸 수 있습니다.")
    if recover:
        print("이 코드로 새 기기를 등록하면 예전 기기, 로그인, 토큰이 모두 끊깁니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
