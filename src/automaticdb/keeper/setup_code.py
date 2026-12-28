"""첫 관리자를 등록하거나 기기를 모두 잃은 관리자를 되살릴 코드를 낸다.

집행 계정으로 도는 별도의 프로세스다. 이 PC에서 명령을 칠 수 있는 사람만 코드를 볼 수 있다.
"""

from __future__ import annotations

import sys

import psycopg

from automaticdb.access import limits
from automaticdb.access.secret import new_setup_code, setup_code_digest
from automaticdb.keeper.database import connect
from automaticdb.keeper.registration import refuses_synced
from automaticdb.layout import Layout


def command(layout: Layout, *, recover: bool, allow_synced: bool) -> list[str]:
    """이 일을 할 프로세스의 명령."""
    kind = "recover" if recover else "first"
    synced = "synced" if allow_synced else "by-policy"
    place = str(layout.socket)
    return [sys.executable, "-m", "automaticdb.keeper.setup_code", place, kind, synced]


def _issue(conn: psycopg.Connection, *, recover: bool, allow_synced: bool) -> str | None:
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
            "INSERT INTO access.invitation (code_hash, recovers, allows_synced, expires_at)"
            " VALUES (%s, %s, %s, now() + %s)",
            [setup_code_digest(code), admin[0] if admin else None, allow_synced, limits.SETUP_CODE],
        )
    return code


def main() -> int:
    folder, kind, synced = sys.argv[1:]
    recover, allow_synced = kind == "recover", synced == "synced"
    try:
        with connect(folder) as conn:
            code = _issue(conn, recover=recover, allow_synced=allow_synced)
            refused = refuses_synced(conn)
    except psycopg.OperationalError:
        print(
            "데이터베이스에 연결하지 못했습니다. 먼저 `automaticdb start`로 실행하세요.",
            file=sys.stderr,
        )
        return 1
    if code is None:
        print(
            "아직 등록된 관리자가 없습니다. --recover 없이 실행하세요."
            if recover
            else "이미 등록된 관리자가 있습니다. 화면에서 로그인하세요.\n"
            "패스키를 모두 잃어버렸다면 `automaticdb setup-code --recover`를 실행하세요.",
            file=sys.stderr,
        )
        return 1
    print(f"설정 코드: {code}")
    print(f"{limits.SETUP_CODE.seconds // 60}분 동안 한 번만 사용할 수 있습니다.")
    if recover:
        print(
            "이 코드로 새 패스키를 등록하면 기존 패스키와 토큰은 모두 사용할 수 없고, "
            "로그인도 풀립니다."
        )
    if recover and refused:
        print(
            "동기화되는 패스키를 등록하면, 동기화 패스키를 차단한 설정도 함께 해제됩니다."
            if allow_synced
            else "동기화되는 패스키(iCloud 키체인 등)는 차단되어 있습니다. 보안 키가 없으면 "
            "--allow-synced를 붙여 다시 실행하세요."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
