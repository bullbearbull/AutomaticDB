"""켜고, 끄고, 갑자기 죽었을 때."""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Callable

import pytest

from tests.conftest import Server, wait_for


def _postgres_pid(server: Server) -> int:
    lines = (server.home / "postgres" / "data" / "postmaster.pid").read_text().splitlines()
    return int(lines[0])


def _web_pids(server: Server) -> list[int]:
    """웹의 어미와 그 자식들."""
    assert server.process is not None
    found = subprocess.run(
        ["ps", "-Ao", "pid=,pgid=,ppid=,args="], capture_output=True, text=True, check=True
    )
    rows = [line.split(None, 3) for line in found.stdout.splitlines()]
    leader = next(
        pid
        for pid, _, ppid, args in rows
        if ppid == str(server.process.pid) and "automaticdb.web" in args
    )
    return [int(leader)] + [int(p) for p, group, _, _ in rows if group == leader and p != leader]


def _alive(pid: int) -> bool:
    """돌고 있는가. 끝났지만 아직 거두지 않은 것(Z)은 돌지 않는 것으로 본다."""
    found = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return found.stdout.strip() not in ("", "Z", "Zs")


def test_commands_before_the_first_start(new_server: Callable[[], Server]) -> None:
    server = new_server()
    assert server.command("status").returncode == 1
    assert "돌고 있지 않습니다" in server.command("stop").stdout
    answer = server.command("sample")
    assert answer.returncode == 1
    assert "Traceback" not in answer.stderr


def test_data_survives_restarts_and_crashes(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    assert "넣었습니다" in server.command("sample").stdout
    assert "이미 있습니다" in server.command("sample").stdout

    def count() -> int:
        return len(server.rows(table="sample_purchase_order"))

    assert count() == 40
    assert server.command("status").returncode == 0
    again = server.command("start")
    assert again.returncode == 1
    assert "이미 실행 중" in again.stderr

    # 끄고 켠다.
    old = _web_pids(server)
    assert "껐습니다" in server.command("stop").stdout
    assert server.process is not None and server.process.wait(10) == 0
    assert not any(_alive(pid) for pid in old)
    server.start()
    assert count() == 40

    # PostgreSQL만 죽는다. 웹은 살아서 답하고, 곧 다시 이어진다.
    before = _postgres_pid(server)
    os.kill(before, signal.SIGKILL)
    status, answer = server.call("/v1/tables")
    assert status == 200 or (status, answer["error"]["code"]) == (503, "unavailable")
    wait_for(
        lambda: server.call("/v1/health")[0] == 200 and _postgres_pid(server) != before,
        "PostgreSQL 다시 켜기",
    )
    assert count() == 40

    # 웹의 어미만 죽는다. 남은 워커가 포트를 잡고 있지 않아야 한다.
    old = _web_pids(server)
    assert len(old) > 2
    os.kill(old[0], signal.SIGKILL)
    wait_for(lambda: not any(_alive(pid) for pid in old), "남은 워커 치우기")
    wait_for(server.healthy, "웹 다시 켜기")
    assert count() == 40

    # 관리 프로세스가 갑자기 죽는다. 웹은 스스로 끝나고, 다시 켜면 남은 PostgreSQL을 치운다.
    old = _web_pids(server)
    before = _postgres_pid(server)
    server.process.kill()
    server.process.wait()
    wait_for(lambda: not any(_alive(pid) for pid in old), "홀로 남은 웹이 끝나기")
    assert _alive(before)
    server.start()
    assert not _alive(before)
    assert count() == 40


@pytest.mark.parametrize("asked", [signal.SIGINT, signal.SIGTERM])
def test_stopping_during_the_first_setup_leaves_nothing_broken(
    new_server: Callable[[], Server], asked: signal.Signals
) -> None:
    server = new_server()
    server.launch()
    assert server.process is not None
    wait_for((server.home / "postgres" / "data.new").exists, "데이터 폴더를 만들기 시작")
    server.process.send_signal(asked)
    assert server.process.wait(60) == 0, server.output.read_text()
    assert "Traceback" not in server.output.read_text()
    server.start()
    assert server.command("sample").returncode == 0


def test_a_used_port_is_reported(new_server: Callable[[], Server], server: Server) -> None:
    other = new_server()
    other.port = server.port
    other.launch()
    assert other.process is not None
    assert other.process.wait(30) == 1
    assert "포트를 쓸 수 없습니다" in other.output.read_text()


def test_a_changed_migration_is_noticed(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    server.stop()
    record = server.home / "postgres" / "setup.json"
    record.unlink()
    # 기록만 없어졌으면 처음부터 다시 확인하고 그대로 켠다.
    server.start()
    assert record.exists()
