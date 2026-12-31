"""진짜 PostgreSQL과 웹을 켜서 시험한다.

보통 사용자로 돌리면 사용자 계정 방식을, 관리자로 돌리면 전용 계정 방식을 시험한다. 관리자로
돌리는 것은 `AUTOMATICDB_TEST_DEDICATED=1`을 적었을 때만 한다.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from automaticdb.layout import DB_ACCOUNT, KEEPER_ACCOUNT, WEB_ACCOUNT, current_account
from automaticdb.postgres import find_binaries
from tests.device import Device

START_LIMIT_S = 60

# 이 컴퓨터에 만들어 둔 AI가 있어도, 따로 적은 시험이 아니면 쓰지 않는다.
os.environ["AUTOMATICDB_LLAMA"] = "/nonexistent"
# 메모리가 작은 컴퓨터에서도 같은 모델을 고른 것으로 시험한다.
os.environ["AUTOMATICDB_AI_MEMORY"] = "16"

DEDICATED = os.geteuid() == 0
WEB = WEB_ACCOUNT if DEDICATED else current_account()
KEEPER = KEEPER_ACCOUNT if DEDICATED else current_account()


def wait_for(condition: Callable[[], bool], what: str, limit_s: float = START_LIMIT_S) -> None:
    deadline = time.monotonic() + limit_s
    while not condition():
        assert time.monotonic() < deadline, f"제때 되지 않았다: {what}"
        time.sleep(0.1)


class Server:
    """시험용으로 켠 프로그램 하나."""

    def __init__(self, home: Path, python: str = sys.executable) -> None:
        self.home = home
        #: 프로그램을 설치한 환경의 파이썬.
        self.python = python
        #: 켤 때 파이썬에 줄 인자.
        self.program = ["-m", "automaticdb"]
        self.output = home.parent / f"{home.name}.log"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port: int = probe.getsockname()[1]
        self.process: subprocess.Popen[bytes] | None = None
        #: 로그인한 사람의 쿠키와 화면의 값. 부를 때마다 싣는다.
        self.login: dict[str, str] = {}

    @property
    def origin(self) -> str:
        return f"http://localhost:{self.port}"

    def command(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.python, "-m", "automaticdb", *words, "--home", str(self.home)],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def launch(self, *words: str, screen: int | None = None) -> None:
        """켠다. `screen`은 알리는 글을 받을 곳이고, 적지 않으면 파일에 남긴다."""
        with self.output.open("ab") as output:
            place = ["--home", str(self.home), "--port", str(self.port), *words]
            self.process = subprocess.Popen(
                [self.python, *self.program, "start", *place],
                stdout=screen or output,
                stderr=screen or output,
            )

    def start(self, *words: str) -> None:
        self.launch(*words)
        wait_for(self.healthy, "켜기")

    def stop(self) -> None:
        assert self.process is not None
        self.process.send_signal(signal.SIGTERM)
        assert self.process.wait(60) == 0

    def healthy(self) -> bool:
        assert self.process is not None
        assert self.process.poll() is None, self.output.read_text()
        try:
            return self.call("/v1/health")[0] == 200
        except OSError:
            return False

    def send(
        self,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        method: str | None = None,
    ) -> tuple[int, dict[str, Any], Message]:
        """로그인을 싣지 않고 적은 대로만 보낸다."""
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers={"Content-Type": "application/json", **(headers or {})},
            method=method,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=20) as answer:
                return answer.status, json.load(answer), answer.headers
        except urllib.error.HTTPError as error:
            return error.code, json.load(error), error.headers

    def call(
        self,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        method: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        status, answer, _ = self.send(path, body, {**self.login, **(headers or {})}, method)
        return status, answer

    def ask(self, path: str, body: Any = None, method: str | None = None) -> dict[str, Any]:
        """되어야 하는 요청의 답."""
        status, answer = self.call(path, body, method=method)
        assert status == 200, answer
        data: dict[str, Any] = answer["data"]
        return data

    def setup_code(self, *words: str) -> str:
        answer = self.command("setup-code", *words)
        assert answer.returncode == 0, answer.stderr
        return answer.stdout.split("설정 코드: ")[1].split()[0]

    def register(self, device: Device | None = None, *words: str) -> Device:
        """설정 코드로 등록하고 그 사람으로 로그인해 둔다."""
        device = device or Device(self.origin)
        self.login = {}
        asked = self.ask(
            "/v1/registrations",
            {"code": self.setup_code(*words), "name": "김관리", "label": "첫 기기"},
        )
        self._enter(
            f"/v1/registrations/{asked['registration_id']}",
            {"credential": device.register(asked["options"])},
        )
        return device

    def log_in(self, device: Device) -> None:
        asked = self.ask("/v1/login", {})
        credential = device.sign(asked["options"])
        self._enter(f"/v1/login/{asked['login_id']}", {"credential": credential})

    def _enter(self, path: str, body: Any) -> None:
        status, answer, headers = self.send(path, body)
        assert status == 200, answer
        self.login = {
            "Cookie": headers["Set-Cookie"].split(";")[0],
            "X-AutomaticDB-Page": answer["data"]["page_key"],
        }

    def change(self, device: Device, **change: Any) -> tuple[int, dict[str, Any]]:
        """바꿀 것을 적고 기기로 확인한다. 적을 때 거절하면 그 답을 돌려준다."""
        status, asked = self.call("/v1/admin/confirmations", {"change": change})
        if status != 200:
            return status, asked
        return self.call(
            f"/v1/admin/confirmations/{asked['data']['confirmation_id']}",
            {"credential": device.sign(asked["data"]["options"])},
        )

    def add_device(self, device: Device, new: Device) -> tuple[int, dict[str, Any]]:
        status, asked = self.change(device, action="device.add", label="둘째 기기")
        assert status == 200, asked
        return self.call(
            "/v1/admin/devices",
            {
                "registration_id": asked["data"]["registration_id"],
                "credential": new.register(asked["data"]["options"]),
            },
        )

    def query(self, **body: Any) -> tuple[int, dict[str, Any]]:
        return self.call("/v1/query", body)

    def rows(self, **body: Any) -> list[list[Any]]:
        status, answer = self.query(**body)
        assert status == 200, answer
        rows: list[list[Any]] = answer["data"]["rows"]
        return rows


_RUN = """
import sys, psycopg
folder, database, role, *statements = sys.argv[1:]
with psycopg.connect(host=folder, dbname=database, user=role, autocommit=True) as conn:
    for text in statements:
        cursor = conn.execute(text)
    print(cursor.fetchone()[0] if cursor.description else "done")
"""


def pids_of(server: Server, module: str) -> list[int]:
    """관리 프로세스가 켠 자식과, 그 자식이 켠 것들."""
    assert server.process is not None
    # `-ww`가 없으면 긴 명령이 80자에서 잘린다.
    found = subprocess.run(
        ["ps", "-Awwo", "pid=,pgid=,ppid=,args="], capture_output=True, text=True, check=True
    )
    rows = [line.split(None, 3) for line in found.stdout.splitlines()]
    leader = next(
        pid for pid, _, ppid, args in rows if ppid == str(server.process.pid) and module in args
    )
    return [int(leader)] + [int(p) for p, group, _, _ in rows if group == leader and p != leader]


def run_python(account: str, code: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    """그 운영체제 계정으로 파이썬 코드를 돌린다. 보통 사용자이면 자기 계정으로만 돌린다."""
    return subprocess.run(
        [sys.executable, "-c", code, *arguments],
        capture_output=True,
        text=True,
        cwd="/",
        check=False,
        user=account if DEDICATED else None,
        group=pwd.getpwnam(account).pw_gid if DEDICATED else None,
        extra_groups=[] if DEDICATED else None,
    )


def as_account(
    server: Server, account: str, role: str, *statements: str
) -> subprocess.CompletedProcess[str]:
    """그 운영체제 계정으로 DB에 바로 붙어 본다."""
    return run_python(account, _RUN, str(server.home / "run"), "automaticdb", role, *statements)


def read_stopped(server: Server, statement: str) -> list[str]:
    """꺼 둔 서버의 DB를 단독 모드로 열어 한 컬럼을 읽는다."""
    answer = subprocess.run(
        [
            str(find_binaries() / "postgres"),
            "--single",
            "-D",
            str(server.home / "postgres" / "data"),
            "automaticdb",
        ],
        input=f"{statement}\n",
        capture_output=True,
        text=True,
        cwd="/",
        check=True,
        user=DB_ACCOUNT if DEDICATED else None,
        group=pwd.getpwnam(DB_ACCOUNT).pw_gid if DEDICATED else None,
        extra_groups=[] if DEDICATED else None,
    )
    # 한 칸이 `\t 1: 이름 = "값"\t(typeid = ...)`으로 나온다.
    return re.findall(r'^\t 1: \w+ = "(.*)"\t', answer.stdout, re.MULTILINE)


@pytest.fixture(scope="session")
def make_server() -> Iterator[Callable[[], Server]]:
    if DEDICATED and os.environ.get("AUTOMATICDB_TEST_DEDICATED") != "1":
        pytest.skip("관리자로 시험하려면 AUTOMATICDB_TEST_DEDICATED=1을 적는다")
    # 소켓의 경로에 한도가 있어 짧은 곳에 둔다.
    base = Path(tempfile.mkdtemp(prefix="adb", dir="/tmp"))
    base.chmod(0o755)
    made: list[Server] = []

    def make() -> Server:
        server = Server(base / str(len(made)))
        made.append(server)
        return server

    yield make
    _stop(made)
    shutil.rmtree(base)


@pytest.fixture(scope="module")
def new_server(make_server: Callable[[], Server]) -> Iterator[Callable[[], Server]]:
    """새 데이터 폴더의 서버를 만든다. 한 파일의 시험이 끝나면 모두 끈다.

    macOS는 PostgreSQL을 한 번에 서른 개쯤까지만 켤 수 있다.
    """
    made: list[Server] = []

    def make() -> Server:
        made.append(make_server())
        return made[-1]

    yield make
    _stop(made)


def _stop(servers: list[Server]) -> None:
    for server in servers:
        if server.process is not None and server.process.poll() is None:
            server.stop()


@pytest.fixture(scope="session")
def server(make_server: Callable[[], Server]) -> Server:
    """지어낸 자료를 넣고 로그인해 둔 것. 여러 시험이 함께 쓰므로 끄거나 바꾸지 않는다."""
    one = make_server()
    one.start()
    one.register()
    added = one.command("sample")
    assert added.returncode == 0, added.stderr
    return one
