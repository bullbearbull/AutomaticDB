"""진짜 PostgreSQL과 웹을 켜서 시험한다.

보통 사용자로 돌리면 사용자 계정 방식을, 관리자로 돌리면 전용 계정 방식을 시험한다. 관리자로
돌리는 것은 `AUTOMATICDB_TEST_DEDICATED=1`을 적었을 때만 한다.
"""

from __future__ import annotations

import json
import os
import pwd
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
from pathlib import Path
from typing import Any

import pytest

from automaticdb.layout import KEEPER_ACCOUNT, WEB_ACCOUNT, current_account

START_LIMIT_S = 60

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

    def __init__(self, home: Path) -> None:
        self.home = home
        self.output = home.parent / f"{home.name}.log"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port: int = probe.getsockname()[1]
        self.process: subprocess.Popen[bytes] | None = None

    def command(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "automaticdb", *words, "--home", str(self.home)],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def launch(self) -> None:
        with self.output.open("ab") as output:
            place = ["--home", str(self.home), "--port", str(self.port)]
            self.process = subprocess.Popen(
                [sys.executable, "-m", "automaticdb", "start", *place],
                stdout=output,
                stderr=output,
            )

    def start(self) -> None:
        self.launch()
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

    def call(
        self, path: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, Any]]:
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=20) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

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


@pytest.fixture(scope="session")
def new_server() -> Iterator[Callable[[], Server]]:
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
    for server in made:
        if server.process is not None and server.process.poll() is None:
            server.stop()
    shutil.rmtree(base)


@pytest.fixture(scope="session")
def server(new_server: Callable[[], Server]) -> Server:
    """지어낸 자료를 넣어 둔 것. 여러 시험이 함께 쓰므로 끄거나 바꾸지 않는다."""
    one = new_server()
    one.start()
    added = one.command("sample")
    assert added.returncode == 0, added.stderr
    return one
