"""명령."""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import signal
import subprocess
import sys
import time
import zoneinfo
from pathlib import Path

from automaticdb import __version__
from automaticdb.errors import SetupError

DEFAULT_PORT = 8710
DEFAULT_WORKERS = 2


def main(arguments: list[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    if sys.platform == "win32":
        print("아직 macOS와 리눅스만 지원합니다.", file=sys.stderr)
        return 1
    try:
        handler = {
            "start": _start,
            "stop": _stop,
            "status": _status,
            "sample": _sample,
            "setup-code": _setup_code,
            "change-devices": _change_devices,
            "number-key": _number_key,
            "setup-accounts": _setup_accounts,
            "update": _update,
        }[options.command]
        return handler(options)
    except SetupError as error:
        print(error, file=sys.stderr)
        return 1
    except OSError as error:
        print(f"파일을 읽거나 쓰지 못했습니다: {error}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="automaticdb", description="PostgreSQL 데이터 미들웨어")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    home = argparse.ArgumentParser(add_help=False)
    home.add_argument("--home", type=Path, help="데이터 폴더. 생략하면 기본 위치를 사용")
    start = commands.add_parser("start", parents=[home], help="실행(종료하려면 Ctrl+C)")
    start.add_argument("--port", type=int, default=DEFAULT_PORT, help="기본값 %(default)s")
    start.add_argument(
        "--workers", type=int, default=DEFAULT_WORKERS, help="웹 워커 수. 기본값 %(default)s"
    )
    start.add_argument(
        "--timezone",
        help="시간대(예: Asia/Seoul). 생략하면 이 PC의 시간대를 사용",
    )
    # 업데이트가 새 버전을 시험할 때 붙인다. 앞선 버전도 붙이므로 바꾸지 않는다.
    start.add_argument("--trial", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("stop", parents=[home], help="종료")
    commands.add_parser("status", parents=[home], help="실행 상태 확인")
    commands.add_parser("sample", parents=[home], help="예시 데이터 넣기")
    code = commands.add_parser(
        "setup-code", parents=[home], help="첫 관리자를 등록할 설정 코드 발급"
    )
    code.add_argument(
        "--recover", action="store_true", help="패스키를 모두 잃어버린 관리자를 복구할 코드 발급"
    )
    code.add_argument(
        "--allow-synced",
        action="store_true",
        help="동기화되는 패스키가 차단되어 있어도 허용(--recover와 함께 사용)",
    )
    devices = commands.add_parser(
        "change-devices",
        parents=[home],
        help="중요한 변경에 필요한 패스키 수를 확인하거나 낮추기",
    )
    devices.add_argument("devices", type=int, nargs="?", help="새 개수. 생략하면 현재 값을 표시")
    key = commands.add_parser(
        "number-key", parents=[home], help="가려진 번호의 암호화 키 표시(따로 보관하세요)"
    )
    key.add_argument("--restore", action="store_true", help="보관해 둔 암호화 키 복구")
    commands.add_parser(
        "update", parents=[home], help="새 버전을 받아 설치하고, 실행 중이면 다시 시작"
    )
    commands.add_parser(
        "setup-accounts", help="전용 운영체제 계정 만들기(리눅스, 관리자 권한 필요)"
    )
    return parser


def _start(options: argparse.Namespace) -> int:
    from automaticdb.layout import find_layout
    from automaticdb.process import stop_when_abandoned
    from automaticdb.supervisor import serve

    if not 1 <= options.port <= 65535 or not 1 <= options.workers <= 32:
        raise SetupError("포트는 1부터 65535까지, 워커는 1부터 32까지 지정할 수 있습니다.")
    timezone = options.timezone or _host_timezone()
    if timezone is None:
        print(
            "이 PC의 시간대를 알 수 없어 UTC로 실행합니다. --timezone으로 바꿀 수 있습니다.",
            file=sys.stderr,
        )
        timezone = "UTC"
    elif not _is_timezone(timezone):
        raise SetupError(f"모르는 시간대입니다: {timezone}\nAsia/Seoul처럼 적으세요.")
    if options.trial:
        # 업데이트가 갑자기 죽으면 시험도 그만둔다.
        stop_when_abandoned()
    serve(find_layout(options.home), options.port, options.workers, timezone, trial=options.trial)
    return 0


def _host_timezone() -> str | None:
    """이 PC에 정해 둔 시간대의 이름."""
    chosen = os.environ.get("TZ", "").lstrip(":")
    # `KST-9`처럼 지역의 이름이 아닌 것은 쓰지 않는다.
    if _is_timezone(chosen):
        return chosen
    _, found, name = os.path.realpath("/etc/localtime").rpartition("/zoneinfo/")
    return name if found and _is_timezone(name) else None


def _is_timezone(name: str) -> bool:
    return name in zoneinfo.available_timezones()


def _stop(options: argparse.Namespace) -> int:
    from automaticdb.layout import find_layout
    from automaticdb.program import refuse_while_replaced
    from automaticdb.supervisor import running

    refuse_while_replaced()
    layout = find_layout(options.home)
    record = running(layout)
    if record is None:
        print("실행 중이 아닙니다.")
        return 0
    os.kill(record["pid"], signal.SIGTERM)
    deadline = time.monotonic() + 60
    while running(layout) is not None:
        if time.monotonic() > deadline:
            raise SetupError(
                "1분이 지나도 종료되지 않았습니다. AutomaticDB를 실행한 터미널을 확인하세요."
            )
        time.sleep(0.2)
    print("종료했습니다.")
    return 0


def _status(options: argparse.Namespace) -> int:
    from automaticdb.layout import find_layout
    from automaticdb.process import ask_health
    from automaticdb.program import refuse_while_replaced
    from automaticdb.supervisor import running

    refuse_while_replaced()
    layout = find_layout(options.home)
    record = running(layout)
    if record is None:
        print(f"실행 중이 아닙니다. 폴더: {layout.home}")
        return 1
    address = f"http://localhost:{record['port']}"
    health = ask_health(record["port"])
    if health is None:
        print(f"실행 중이지만 응답하지 않습니다. 주소: {address}")
        return 1
    print(f"실행 중입니다. 주소: {address}, 폴더: {layout.home}")
    for item in health["notes"]:
        print(f"- {item['message']}")
    return 0


def _sample(options: argparse.Namespace) -> int:
    from automaticdb import sample
    from automaticdb.layout import find_layout
    from automaticdb.program import refuse_while_replaced
    from automaticdb.supervisor import run_as

    refuse_while_replaced()
    layout = find_layout(options.home)
    return run_as(layout.keeper_account, sample.command(layout))


def _setup_code(options: argparse.Namespace) -> int:
    from automaticdb.keeper import setup_code
    from automaticdb.layout import find_layout
    from automaticdb.program import refuse_while_replaced
    from automaticdb.supervisor import run_as, running

    refuse_while_replaced()
    if options.allow_synced and not options.recover:
        raise SetupError("--allow-synced는 --recover와 함께 사용하세요.")
    layout = find_layout(options.home)
    record = running(layout)
    if record is None:
        raise SetupError("실행 중이 아닙니다. 먼저 `automaticdb start`로 실행하세요.")
    command = setup_code.command(layout, recover=options.recover, allow_synced=options.allow_synced)
    ended = run_as(layout.keeper_account, command)
    if ended == 0:
        print(f"이 PC의 브라우저에서 http://localhost:{record['port']} 을 열고 코드를 입력하세요.")
    return ended


def _change_devices(options: argparse.Namespace) -> int:
    from automaticdb.keeper import change_devices
    from automaticdb.layout import find_layout
    from automaticdb.program import refuse_while_replaced
    from automaticdb.supervisor import run_as, running

    refuse_while_replaced()
    layout = find_layout(options.home)
    if running(layout) is None:
        raise SetupError("실행 중이 아닙니다. 먼저 `automaticdb start`로 실행하세요.")
    return run_as(layout.keeper_account, change_devices.command(layout, options.devices))


def _number_key(options: argparse.Namespace) -> int:
    from automaticdb.keeper import number_key
    from automaticdb.layout import find_layout
    from automaticdb.program import refuse_while_replaced
    from automaticdb.supervisor import run_as, running

    refuse_while_replaced()
    layout = find_layout(options.home)
    if running(layout) is None:
        raise SetupError("실행 중이 아닙니다. 먼저 `automaticdb start`로 실행하세요.")
    text = ""
    if options.restore:
        # 터미널에 남지 않게 받는다.
        text = (
            getpass.getpass("보관해 둔 암호화 키: ") if sys.stdin.isatty() else sys.stdin.readline()
        )
    return run_as(
        layout.keeper_account, number_key.command(layout, restore=options.restore), text_in=text
    )


def _update(options: argparse.Namespace) -> int:
    from automaticdb.update import update

    return update(options.home)


def _setup_accounts(_options: argparse.Namespace) -> int:
    from automaticdb.layout import (
        AI_ACCOUNT,
        DB_ACCOUNT,
        KEEPER_ACCOUNT,
        WEB_ACCOUNT,
        account_exists,
    )

    tool = shutil.which("useradd")
    if not sys.platform.startswith("linux") or tool is None:
        raise SetupError("전용 계정은 아직 리눅스에서만 만들 수 있습니다.")
    if os.geteuid() != 0:
        raise SetupError("관리자 권한으로 실행하세요. (예: sudo automaticdb setup-accounts)")
    for name in (DB_ACCOUNT, WEB_ACCOUNT, KEEPER_ACCOUNT, AI_ACCOUNT):
        if account_exists(name):
            print(f"이미 있습니다: {name}")
            continue
        subprocess.run(
            [
                tool,
                "--system",
                "--user-group",
                "--no-create-home",
                "--home-dir",
                "/nonexistent",
                "--shell",
                "/usr/sbin/nologin",
                name,
            ],
            check=True,
        )
        print(f"만들었습니다: {name}")
    return 0
