"""PostgreSQL과 웹과 집행을 켜고, 죽으면 다시 켜고, 함께 끈다."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import pwd
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import IO, Any

from automaticdb import dbsetup
from automaticdb.ai.llama import find_llama
from automaticdb.errors import SetupError
from automaticdb.extension.known import EXTENSIONS
from automaticdb.layout import Layout
from automaticdb.postgres import (
    child_environment,
    find_binaries,
    find_running,
    is_ready,
    server_command,
    wait_until_off,
    web_connections,
)
from automaticdb.process import ask_health, open_local, say
from automaticdb.program import (
    PACKAGE,
    find_commit,
    in_use,
    is_being_replaced,
    is_updating,
    run_again,
)

_READY_LIMIT_S = 60.0
_STOP_LIMIT_S = 20.0
#: 이만큼 살아 있었으면 다음에 죽어도 바로 다시 켠다.
_STEADY_S = 60.0
_LONGEST_WAIT_S = 30.0
#: 시험으로 켠 것이 답한 뒤에도 이만큼은 살아 있어야 한다.
_TRIAL_STEADY_S = 3.0
#: 다시 켤 준비를 하고 멈추라는 신호. 앞선 버전의 `update`도 보내므로 바꾸지 않는다.
PAUSE = signal.SIGUSR1
#: 이 프로그램의 설정으로 쓰는 환경 변수.
SETTING_PREFIX = "AUTOMATICDB_"
#: 인터넷에서 내려받는 프로세스에 물려주는 설정. 회사 프록시를 거쳐야 할 수 있다.
_FOR_OUTSIDE = (
    "HTTPS_PROXY",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)


def account_options(account: str) -> dict[str, Any]:
    """그 운영체제 계정으로 자식을 켜는 인자. 보통 사용자는 자기 계정으로만 켤 수 있다."""
    if os.geteuid() != 0:
        return {}
    entry = pwd.getpwnam(account)
    return {"user": entry.pw_uid, "group": entry.pw_gid, "extra_groups": []}


def run_as(account: str, command: list[str], *, text_in: str = "") -> int:
    """그 계정으로 명령을 끝까지 돌리고 끝난 값을 돌려준다. `text_in`은 표준 입력으로 준다."""
    try:
        return subprocess.run(
            command,
            env=child_environment(),
            cwd="/",
            input=text_in.encode(),
            check=False,
            # 도중에 Ctrl+C를 눌러도 하던 일은 마친다. 반쯤 바꾼 채로 남지 않는다.
            start_new_session=True,
            **account_options(account),
        ).returncode
    except PermissionError as error:
        raise SetupError(_unreadable(account)) from error


def _unreadable(account: str) -> str:
    return (
        f"{account} 계정이 이 프로그램을 읽을 수 없습니다: {sys.executable}\n"
        "모든 계정이 읽을 수 있는 폴더(예: /opt)에 설치하세요."
    )


@dataclass
class _Child:
    """맡아서 돌보는 자식 프로세스 하나."""

    name: str
    command: list[str]
    account: str
    stop_signal: signal.Signals
    environment: dict[str, str] = field(default_factory=dict)
    process: subprocess.Popen[bytes] | None = None
    started_at: float = 0.0
    wait_s: float = 0.0
    retry_at: float = 0.0

    def start(self) -> subprocess.Popen[bytes]:
        try:
            self.process = subprocess.Popen(
                self.command,
                env=child_environment(**self.environment),
                cwd="/",
                # 이쪽이 갑자기 죽으면 이 통로가 닫힌다. 웹과 집행은 그것을 보고 스스로 끝난다.
                stdin=subprocess.PIPE,
                # Ctrl+C가 자식에게 바로 가지 않게 한다. 끄는 차례를 이쪽이 정한다.
                start_new_session=True,
                **account_options(self.account),
            )
        except PermissionError as error:
            raise SetupError(_unreadable(self.account)) from error
        self.started_at = time.monotonic()
        return self.process

    def look_after(self) -> None:
        """죽었으면 다시 켠다. 켜자마자 죽기를 되풀이하면 점점 뜸하게 켠다."""
        now = time.monotonic()
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                return
            steady = now - self.started_at >= _STEADY_S
            self.wait_s = (
                1.0 if steady or not self.wait_s else min(self.wait_s * 2, _LONGEST_WAIT_S)
            )
            self.retry_at = now + self.wait_s
            say(
                f"{self.name}이(가) 멈췄습니다(끝난 값 {code}). "
                f"{self.wait_s:.0f}초 뒤에 다시 켭니다."
            )
            self._forget()
        elif now >= self.retry_at:
            self.start()

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.send_signal(self.stop_signal)
        try:
            self.process.wait(_STOP_LIMIT_S)
        except subprocess.TimeoutExpired:
            say(f"{self.name}이(가) 제때 끝나지 않아 강제로 끝냅니다.")
            self.process.kill()
            self.process.wait()
        self._forget()

    def _forget(self) -> None:
        if self.process is None:
            return
        if self.process.stdin is not None:
            self.process.stdin.close()
        # 어미만 죽고 남은 웹 워커가 포트를 잡고 있으면 새로 켜지 못한다.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process = None


def _make_folders(layout: Layout) -> None:
    layout.home.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        # 관리자 권한으로 만지는 폴더는 관리자만 바꿀 수 있어야 한다.
        home = layout.home.stat()
        if home.st_uid != 0 or home.st_mode & 0o022:
            raise SetupError(f"관리자만 쓸 수 있는 폴더를 고르세요: {layout.home}")
    # 사용자 계정으로 돌 때는 다른 사용자가 소켓에도 닿지 못하게 한다. 전용 계정으로 돌 때는
    # 웹과 집행이 소켓에 닿아야 하고, 누가 붙는지는 PostgreSQL이 운영체제 계정을 보고 가린다.
    for folder, account, mode in (
        (layout.private, layout.db_account, 0o700),
        (layout.socket, layout.db_account, 0o755 if layout.dedicated else 0o700),
        (layout.keys, layout.keeper_account, 0o700),
    ):
        _make_folder(folder, account, account, mode)
    if layout.ai_account is not None:
        # 웹은 폴더를 지나 소켓에만 닿는다. 그 안에 만드는 소켓도 웹의 그룹을 따른다.
        mode = 0o2710 if layout.dedicated else 0o700
        _make_folder(layout.ai, layout.ai_account, layout.web_account, mode)
    if layout.install_account is not None:
        _make_extension_folders(layout, layout.install_account)


def _make_extension_folders(layout: Layout, installer: str) -> None:
    layout.extensions.mkdir(exist_ok=True)
    layout.extensions.chmod(0o755)
    shared = layout.dedicated
    for name, account, group, mode in (
        # 웹은 새 버전을 찾아보라고만 하고, 놓으라고 시키는 소켓에는 집행만 닿는다.
        ("install", installer, layout.web_account, 0o2710),
        ("order", installer, layout.keeper_account, 0o2710),
        # 놓인 프로그램은 누구나 읽을 수 있고, 놓는 쪽만 고칠 수 있다.
        ("programs", installer, installer, 0o755),
        # 놓는 쪽은 이 폴더를 지나, 켰는지 적은 파일만 읽는다.
        *((key, one, layout.web_account, 0o2711) for key, one in layout.extension_accounts.items()),
    ):
        _make_folder(layout.extensions / name, account, group, mode if shared else 0o700)


def _make_folder(folder: Path, account: str, group: str, mode: int) -> None:
    folder.mkdir(exist_ok=True)
    if os.geteuid() == 0:
        os.chown(folder, pwd.getpwnam(account).pw_uid, pwd.getpwnam(group).pw_gid)
    folder.chmod(mode)


def _arrangement(port: int) -> dict[str, Any]:
    """다른 명령이 알아야 하는 것. 업데이트는 적힌 대로 새 버전을 켜 보고, 이쪽을 다시 켜게 한다."""
    return {
        "pid": os.getpid(),
        "port": port,
        "program": str(PACKAGE),
        # 켠 뒤에 폴더의 프로그램만 바뀌었는지 안다.
        "commit": find_commit(),
        "arguments": sys.argv[1:],
        "environment": {
            name: value
            for name, value in os.environ.items()
            if name.startswith(SETTING_PREFIX) or name == "TZ"
        },
    }


@contextlib.contextmanager
def only_one(
    layout: Layout,
    record: dict[str, Any],
    *,
    limit_s: float = 1.0,
    failure: str = "이 폴더에서 이미 실행 중입니다. `automaticdb status`로 확인하세요.",
) -> Iterator[int]:
    """같은 폴더에서 둘이 돌지 못하게 한다. 누가 도는지도 적어 둔다.

    잠근 파일의 번호를 준다. 자식에게 물려주면 이쪽이 갑자기 죽어도 자식이 끝날 때까지 잠겨 있다.
    """
    with layout.lock.open("a+", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        # `status`가 잠깐 잡고 있을 수 있어 조금 기다려 본다.
        deadline = time.monotonic() + limit_s
        while not _try_lock(file):
            if time.monotonic() < deadline:
                time.sleep(0.1)
                continue
            raise SetupError(failure)
        file.truncate(0)
        json.dump(record, file)
        file.flush()
        try:
            yield file.fileno()
        finally:
            file.truncate(0)


def _try_lock(file: IO[str]) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def running(layout: Layout) -> dict[str, Any] | None:
    """지금 도는 것의 프로세스 번호와 포트와 켠 방법. 돌고 있지 않으면 None."""
    try:
        with layout.lock.open("r", encoding="utf-8") as file:
            if _try_lock(file):
                return None
            record: dict[str, Any] = json.load(file)
            return record
    except (FileNotFoundError, ValueError):
        return None
    except PermissionError as error:
        raise SetupError(f"관리자 권한으로 실행하세요. 읽을 수 없는 파일: {layout.lock}") from error


def _check_port(port: int) -> None:
    for one in open_local(port):
        one.close()


def _free_port() -> int:
    """아무도 쓰지 않는 포트. 시험으로 켠 것은 밖에서 찾아오지 못해야 한다."""
    for _ in range(20):
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port: int = probe.getsockname()[1]
        with contextlib.suppress(SetupError):
            _check_port(port)
            return port
    raise SetupError("시험에 쓸 포트를 찾지 못했습니다.")


def stop_leftover(layout: Layout, binaries: Path) -> None:
    """지난번에 이쪽만 갑자기 죽어 홀로 남은 PostgreSQL을 끈다."""
    deadline = time.monotonic() + _STOP_LIMIT_S
    # `dbsetup`이 함께 남아 있으면, 끈 뒤에도 하던 일을 마치느라 몇 번 더 켠다.
    while find_running(layout.data) is not None and time.monotonic() < deadline:
        run_as(
            layout.db_account,
            [str(binaries / "pg_ctl"), "stop", "-s", "-m", "fast", "-D", str(layout.data)],
        )
        time.sleep(0.1)
    wait_until_off(layout.data)


@dataclass
class _Stop:
    """끄라는 신호를 받았는가."""

    asked: bool = False
    #: 껐다가 다시 켜야 한다. 업데이트가 부탁했거나, 업데이트하는 중에 켰다.
    again: bool = False

    def listen(self) -> None:
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(number, self._on_signal)
        signal.signal(PAUSE, self._on_pause)

    @property
    def is_over(self) -> bool:
        return self.asked or self.again

    def _on_signal(self, _number: int, _frame: FrameType | None) -> None:
        self.asked = True

    def _on_pause(self, _number: int, _frame: FrameType | None) -> None:
        self.again = True


def serve(layout: Layout, port: int, workers: int, timezone: str, *, trial: bool = False) -> None:
    """끄라는 신호가 올 때까지 돈다.

    `trial`이면 업데이트가 새 버전을 시험하는 것이다. 다른 포트로 켜서 답하는지 보고 바로 끈다.
    켜지지 않으면 SetupError가 난다.
    """
    stop = _Stop()
    stop.listen()
    with in_use() as is_free:
        if is_free:
            _serve(layout, _free_port() if trial else port, workers, timezone, stop, trial=trial)
        else:
            stop.again = True
    if not stop.again:
        return
    if is_updating():
        say("업데이트가 끝나면 다시 시작합니다.")
    while (is_updating() or is_being_replaced()) and not stop.asked:
        time.sleep(0.2)
    if not stop.asked:
        run_again()


def _serve(
    layout: Layout, port: int, workers: int, timezone: str, stop: _Stop, *, trial: bool
) -> None:
    binaries = find_binaries()
    _make_folders(layout)
    if trial:
        _check_lent(layout)
    with contextlib.nullcontext() if trial else only_one(layout, _arrangement(port)):
        _check_port(port)
        stop_leftover(layout, binaries)
        if run_as(layout.db_account, dbsetup.command(layout, binaries, trial=trial)) != 0:
            raise SetupError("데이터베이스를 준비하지 못했습니다. 위의 기록을 확인하세요.")
        _look_after_all(layout, binaries, port, workers, timezone, stop, trial=trial)


def _check_lent(layout: Layout) -> None:
    """시험은 업데이트가 잠가 둔 폴더에서 한다. 켠 쪽이 잠그고 자기 번호를 적어 두었는지 본다."""
    holder = running(layout)
    if holder is None or holder["pid"] != os.getppid():
        raise SetupError("--trial은 업데이트할 때만 사용합니다.")


def _look_after_all(
    layout: Layout,
    binaries: Path,
    port: int,
    workers: int,
    timezone: str,
    stop: _Stop,
    *,
    trial: bool,
) -> None:
    database = _Child(
        name="PostgreSQL",
        command=server_command(
            binaries, layout, connections=web_connections(workers) + 10, timezone=timezone
        ),
        account=layout.db_account,
        # 붙어 있는 것을 끊고 바로 끝낸다. 끝내지 못한 일은 되돌려진다.
        stop_signal=signal.SIGINT,
    )
    web = _Child(
        name="웹",
        command=[sys.executable, "-m", "automaticdb.web", str(workers)],
        account=layout.web_account,
        stop_signal=signal.SIGTERM,
        environment={
            "AUTOMATICDB_SOCKET": str(layout.socket),
            "AUTOMATICDB_PORT": str(port),
            "AUTOMATICDB_DEDICATED": "1" if layout.dedicated else "0",
            "AUTOMATICDB_AI": str(layout.ai_socket) if layout.ai_account is not None else "",
            "AUTOMATICDB_EXTENSIONS": (
                str(layout.extensions) if layout.install_account is not None else ""
            ),
        },
    )
    keeper = _Child(
        name="집행",
        command=[
            sys.executable,
            "-m",
            "automaticdb.keeper",
            str(layout.socket),
            str(port),
            str(layout.keys),
            str(layout.order_socket) if layout.install_account is not None else "",
        ],
        account=layout.keeper_account,
        stop_signal=signal.SIGTERM,
    )
    others = [web, keeper]
    if layout.ai_account is not None:
        program = find_llama()
        words = [str(layout.ai), *([str(program)] if program is not None else [])]
        others.append(
            _Child(
                name="AI",
                command=[sys.executable, "-m", "automaticdb.ai", *words],
                account=layout.ai_account,
                stop_signal=signal.SIGTERM,
                environment=_given("AUTOMATICDB_AI_MEMORY", *_FOR_OUTSIDE),
            )
        )
    others += _extension_children(layout, trial=trial)
    try:
        server = database.start()
        deadline = time.monotonic() + _READY_LIMIT_S
        while not stop.is_over and not is_ready(layout, server):
            if server.poll() is not None or time.monotonic() > deadline:
                raise SetupError(f"PostgreSQL이 켜지지 않았습니다. 기록: {layout.log}")
            time.sleep(0.1)
        if not stop.is_over:
            # 웹은 켜지자마자 AI에게 묻는다. 끌 때는 웹이 먼저 꺼져야, 묻던 것을 돌려놓는다.
            for child in reversed(others):
                child.start()
        if trial:
            _try_out([database, *others], port, stop)
            return
        if not stop.is_over:
            _announce(layout, port)
        while not stop.is_over:
            for child in (database, *others):
                child.look_after()
            time.sleep(0.2)
    finally:
        if not trial:
            say("업데이트를 위해 잠시 멈춥니다." if stop.again else "종료하고 있습니다.")
        for child in (*others, database):
            child.stop()


def _given(*names: str) -> dict[str, str]:
    return {name: os.environ[name] for name in names if name in os.environ}


def _extension_children(layout: Layout, *, trial: bool) -> list[_Child]:
    """확장을 놓는 것 하나와, 확장마다 켜는 것 하나."""
    if layout.install_account is None:
        return []
    # 시험으로 켠 것은 듣기만 하고, 놓인 것을 바꾸거나 켜지 않는다.
    words = [str(layout.extensions), *(["trial"] if trial else [])]
    install = _Child(
        name="확장 설치",
        command=[sys.executable, "-m", "automaticdb.extension.install", *words],
        account=layout.install_account,
        stop_signal=signal.SIGTERM,
        # 받을 때 쓰는 도구가 켠 사람의 설정을 읽지 않게, 홈 폴더를 따로 준다.
        environment={
            "HOME": str(layout.extensions / "install" / "home"),
            **_given(*_FOR_OUTSIDE),
        },
    )
    runners = [
        _Child(
            name=f"{EXTENSIONS[key].name} 관리",
            command=[sys.executable, "-m", "automaticdb.extension.run", key, *words],
            account=account,
            stop_signal=signal.SIGTERM,
        )
        for key, account in layout.extension_accounts.items()
    ]
    return [install, *runners]


def _try_out(children: list[_Child], port: int, stop: _Stop) -> None:
    """시험으로 켠 것이 모두 살아서 답하는지 본다."""
    deadline = time.monotonic() + _READY_LIMIT_S
    answered_at: float | None = None
    while answered_at is None or time.monotonic() - answered_at < _TRIAL_STEADY_S:
        if stop.is_over:
            raise SetupError("새 버전의 시험을 그만두었습니다.")
        for child in children:
            if child.process is None or child.process.poll() is not None:
                raise SetupError(f"{child.name}이(가) 켜지자마자 멈췄습니다.")
        if answered_at is None:
            if ask_health(port) is not None:
                answered_at = time.monotonic()
            elif time.monotonic() > deadline:
                raise SetupError("웹이 제때 응답하지 않았습니다.")
        time.sleep(0.2)


def _announce(layout: Layout, port: int) -> None:
    say(f"http://localhost:{port} 에서 실행 중입니다. 이 PC에서만 열 수 있습니다.")
    if not layout.dedicated:
        say(
            "일반 사용자 계정으로 실행 중입니다. "
            "이 계정으로 실행한 다른 프로그램도 데이터를 읽고 바꿀 수 있습니다."
        )
