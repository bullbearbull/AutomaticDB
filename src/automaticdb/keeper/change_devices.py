"""되돌리기 어려운 변경에 필요한 기기의 수.

화면에서는 그 수를 채운 관리자만 바꾼다. 기기가 모자라면 더 등록하거나, 이 PC의 명령으로 낮춘다.
`automaticdb change-devices`가 이 모듈을 집행 계정으로 돌린다. 네트워크로는 부를 수 없다.
"""

from __future__ import annotations

import sys

import psycopg

from automaticdb.keeper.database import connect, fetch_one, record
from automaticdb.layout import Layout


def needed(conn: psycopg.Connection) -> int:
    """지금 정한 수. 줄을 잡고 읽어, 화면과 명령이 함께 바꿔도 앞의 것이 끝난 뒤의 수를 본다."""
    (count,) = fetch_one(conn, "SELECT devices_for_change FROM access.login_policy FOR UPDATE", [])
    return int(count)


def set_needed(conn: psycopg.Connection, account_id: int | None, count: int) -> None:
    before = needed(conn)
    # `changed_at`은 동기화되는 패스키를 막은 때다. 건드리면 남은 날이 달라진다.
    conn.execute("UPDATE access.login_policy SET devices_for_change = %s", [count])
    record(
        conn,
        account_id,
        "change_devices.set",
        {"devices": count, "before": before},
        f"변경에 필요한 패스키 수를 {before}개에서 {count}개로 바꿨습니다.",
    )


def command(layout: Layout, count: int | None) -> list[str]:
    """이 일을 할 프로세스의 명령. 수를 적지 않으면 보여 주기만 한다."""
    words = [] if count is None else [str(count)]
    return [sys.executable, "-m", "automaticdb.keeper.change_devices", str(layout.socket), *words]


def _lower(conn: psycopg.Connection, count: int) -> int:
    with conn.transaction():
        now = needed(conn)
        if count == now:
            print(f"이미 {now}개입니다.")
            return 0
        if not 1 <= count < now:
            print(
                f"지금은 {now}개입니다. 이 명령으로는 1개까지 낮출 수만 있습니다. "
                "늘리려면 화면의 '설정'에서 바꾸세요.",
                file=sys.stderr,
            )
            return 1
        set_needed(conn, None, count)
    if count == 1:
        print("이제 패스키 하나로 토큰을 발급하고, 표를 삭제하고, 설정을 바꿀 수 있습니다.")
    return 0


def main() -> int:
    folder, *words = sys.argv[1:]
    try:
        with connect(folder) as conn:
            if words:
                return _lower(conn, int(words[0]))
            print(f"변경에 필요한 패스키 수: {needed(conn)}개")
            return 0
    except psycopg.OperationalError:
        print(
            "데이터베이스에 연결하지 못했습니다. 먼저 `automaticdb start`로 실행하세요.",
            file=sys.stderr,
        )
        return 1
    except psycopg.errors.UndefinedColumn:
        # 프로그램만 새것이고 DB는 아직 예전 것이다. 켤 때 고친다.
        print(
            "업데이트한 뒤 다시 시작하지 않았습니다. `automaticdb stop`으로 종료하고"
            " `automaticdb start`로 다시 실행하세요.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
