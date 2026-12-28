"""켜고, 끄고, 갑자기 죽었을 때."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
from collections.abc import Callable

import pytest

from automaticdb.postgres import ACCESS_ROLE
from tests.conftest import KEEPER, Server, as_account, wait_for
from tests.device import Device
from tests.loading import Load


def _postgres_pid(server: Server) -> int:
    lines = (server.home / "postgres" / "data" / "postmaster.pid").read_text().splitlines()
    return int(lines[0])


def _pids(server: Server, module: str) -> list[int]:
    """관리 프로세스가 켠 자식과, 그 자식이 켠 것들."""
    assert server.process is not None
    found = subprocess.run(
        ["ps", "-Ao", "pid=,pgid=,ppid=,args="], capture_output=True, text=True, check=True
    )
    rows = [line.split(None, 3) for line in found.stdout.splitlines()]
    leader = next(
        pid for pid, _, ppid, args in rows if ppid == str(server.process.pid) and module in args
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
    assert "실행 중이 아닙니다" in server.command("stop").stdout
    for command in ("sample", "setup-code"):
        answer = server.command(command)
        assert answer.returncode == 1
        assert "automaticdb start" in answer.stderr
        assert "Traceback" not in answer.stderr


def test_data_survives_restarts_and_crashes(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    server.register()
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
    old = _pids(server, "automaticdb.web")
    assert "종료했습니다" in server.command("stop").stdout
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
    old = _pids(server, "automaticdb.web")
    assert len(old) > 2
    os.kill(old[0], signal.SIGKILL)
    wait_for(lambda: not any(_alive(pid) for pid in old), "남은 워커 치우기")
    wait_for(server.healthy, "웹 다시 켜기")
    assert count() == 40

    # 집행이 죽어도 조회는 되고, 곧 다시 이어진다.
    [keeper] = _pids(server, "automaticdb.keeper")
    os.kill(keeper, signal.SIGKILL)
    assert count() == 40
    wait_for(lambda: "집행이(가) 멈췄습니다" in server.output.read_text(), "집행 다시 켜기")
    proposal = {"change": {"action": "device.add", "label": "x"}}
    wait_for(lambda: server.call("/v1/admin/confirmations", proposal)[0] == 200, "집행이 일하기")

    # 관리 프로세스가 갑자기 죽는다. 웹과 집행은 스스로 끝나고, 다시 켜면 남은 PostgreSQL을 치운다.
    old = _pids(server, "automaticdb.web") + _pids(server, "automaticdb.keeper")
    before = _postgres_pid(server)
    server.process.kill()
    server.process.wait()
    wait_for(lambda: not any(_alive(pid) for pid in old), "홀로 남은 것들이 끝나기")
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


def test_work_given_up_is_not_done_later(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    server.register()
    [keeper] = _pids(server, "automaticdb.keeper")

    def waiting() -> str:
        answer = as_account(server, KEEPER, ACCESS_ROLE, "SELECT count(*) FROM access.confirmation")
        assert answer.returncode == 0, answer.stderr
        return answer.stdout.strip()

    # 집행이 답하지 않으면 웹은 10초 뒤에 포기한다. 집행이 깨어나도 그 일은 하지 않는다.
    os.kill(keeper, signal.SIGSTOP)
    try:
        change = {"change": {"action": "device.add", "label": "늦은 것"}}
        status, answer = server.call("/v1/admin/confirmations", change)
        assert (status, answer["error"]["code"]) == (503, "unavailable")
    finally:
        os.kill(keeper, signal.SIGCONT)
    assert server.call("/v1/admin/confirmations", change)[0] == 200
    assert waiting() == "1"


def test_it_works_on_after_the_terminal_is_gone(new_server: Callable[[], Server]) -> None:
    server = new_server()
    reader, writer = os.pipe()
    server.launch(screen=writer)
    os.close(writer)
    wait_for(server.healthy, "켜기")
    os.close(reader)
    # 바꾼 것을 알릴 곳이 없어도 바꾸는 일은 되고, 끌 때도 차례대로 끈다.
    device = server.register()
    assert server.add_device(device, Device(server.origin))[0] == 200
    postgres = _postgres_pid(server)
    server.stop()
    assert not _alive(postgres)


def _has_ipv6() -> bool:
    try:
        socket.create_server(("::1", 0), family=socket.AF_INET6).close()
    except OSError:
        return False
    return True


#: `localhost`가 뜻하는 두 주소.
_LOCAL = [
    pytest.param(socket.AF_INET, "127.0.0.1", id="IPv4"),
    pytest.param(
        socket.AF_INET6,
        "::1",
        id="IPv6",
        marks=pytest.mark.skipif(not _has_ipv6(), reason="이 PC에 IPv6가 없다"),
    ),
]


def test_the_time_zone_is_chosen(new_server: Callable[[], Server]) -> None:
    server = new_server()
    refused = server.command("start", "--timezone", "Seoul")
    assert refused.returncode == 1
    assert "모르는 시간대입니다" in refused.stderr
    server.start("--timezone", "Asia/Seoul")
    server.register()
    text = "번호,때\n1,2026-12-24T00:00:00Z\n"
    Load(server, text, "moments", new={"beonho": {"is_key": True}}).run()
    assert server.rows(table="moments") == [["1", "2026-12-24T09:00:00+09:00"]]
    server.stop()


@pytest.mark.parametrize(("family", "address"), _LOCAL)
def test_both_addresses_of_localhost_answer(
    server: Server, family: socket.AddressFamily, address: str
) -> None:
    with socket.socket(family) as line:
        line.settimeout(20)
        line.connect((address, server.port))
        line.sendall(f"GET /v1/health HTTP/1.1\r\nHost: localhost:{server.port}\r\n\r\n".encode())
        assert line.recv(100).startswith(b"HTTP/1.1 200")


@pytest.mark.parametrize(("family", "address"), _LOCAL)
def test_a_used_port_is_reported(
    new_server: Callable[[], Server], family: socket.AddressFamily, address: str
) -> None:
    server = new_server()
    with socket.create_server((address, server.port), family=family):
        server.launch()
        assert server.process is not None
        assert server.process.wait(30) == 1
    assert "포트를 쓸 수 없습니다" in server.output.read_text()


def test_a_changed_migration_is_noticed(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    server.stop()
    record = server.home / "postgres" / "setup.json"
    record.unlink()
    # 기록만 없어졌으면 처음부터 다시 확인하고 그대로 켠다.
    server.start()
    assert record.exists()
