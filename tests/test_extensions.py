"""확장을 찾고, 확인하고, 설치하고, 켜는 일. PyPI 대신 `fake_shop.py`에서 받는다."""

from __future__ import annotations

import dataclasses
import errno
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlencode

import pytest
from packaging.version import Version

from automaticdb.access.change import ExtensionKey
from automaticdb.extension import install, place, proof, versions
from automaticdb.extension.known import ETL, EXTENSIONS, Extension
from automaticdb.extension.manifest import DoesNotFit, read, read_pins
from automaticdb.extension.shop import Release, Stopped
from automaticdb.extension.wish import Done, Program, Wish, write
from automaticdb.extension.wish import read as read_told
from automaticdb.layout import EXTENSION_ACCOUNTS, INSTALL_ACCOUNT
from tests.conftest import (
    DEDICATED,
    KEEPER,
    WEB,
    Server,
    pids_of,
    read_stopped,
    run_python,
    wait_for,
)
from tests.device import Device
from tests.fake_shop import Shelf

# --- 어느 버전을 고르는가 ---


def _release(version: str, *, withdrawn: bool = False) -> Release:
    return Release(Version(version), f"x-{version}", "", "", "", withdrawn)


@pytest.mark.parametrize(
    ("offered", "installed", "expected"),
    [
        (["0.3.0", "0.10.0", "0.9.0"], None, ["0.10.0", "0.9.0", "0.3.0"]),
        # 정식판이 있으면 그것부터, 없을 때만 시험판.
        (["0.3.0b2", "0.3.0b10"], None, ["0.3.0b10", "0.3.0b2"]),
        (["0.3.0", "0.4.0b1"], None, ["0.3.0", "0.4.0b1"]),
        (["0.4.0.dev1", "0.3.0"], None, ["0.3.0"]),
        # 쓰는 것보다 낮추지 않고, 정식판을 쓰면 시험판으로 가지 않는다.
        (["0.3.0", "0.4.0b1", "0.2.0"], "0.3.0", []),
        (["0.3.0", "0.3.0b2"], "0.3.0b2", ["0.3.0"]),
        (["0.4.0b1", "0.3.0b2"], "0.3.0b2", ["0.4.0b1"]),
        (["0.3.0.post1", "0.3.0"], "0.3.0", ["0.3.0.post1"]),
        ([], None, []),
    ],
)
def test_the_newest_version_comes_first(
    offered: list[str], installed: str | None, expected: list[str]
) -> None:
    now = Version(installed) if installed else None
    found = versions.in_order([_release(one) for one in offered], now)
    assert [str(one.version) for one in found] == expected


def test_a_withdrawn_version_is_not_offered() -> None:
    offered = [_release("0.3.0"), _release("0.4.0", withdrawn=True)]
    assert [str(one.version) for one in versions.in_order(offered, None)] == ["0.3.0"]
    # 깨진 것을 다시 놓을 때는 쓰던 버전도 된다.
    again = versions.in_order(offered, Version("0.3.0"), again=True)
    assert [str(one.version) for one in again] == ["0.3.0"]


# --- 진짜인가 ---

_PROOF = Path(__file__).parent / "proof"
_WHEEL = _PROOF / "iniconfig-2.3.1-py3-none-any.whl"
_TOLD = (_PROOF / "iniconfig-2.3.1.provenance.json").read_bytes()
#: 시험에 쓰는 진짜 패키지와 진짜 증명. 확장과 똑같은 방법으로 배포된 것이다.
_KNOWN = Extension(
    key="x",
    name="x",
    package="iniconfig",
    repository="pytest-dev/iniconfig",
    repository_id="66012563",
    owner_id="8897583",
    workflow="test.yml",
    ref="refs/tags/v2.3.1",
    environment="pypi-upload",
    manifest="",
    program="",
    token="",
)


def _check(file: Path = _WHEEL, told: bytes = _TOLD, other: dict[str, str] | None = None) -> None:
    proof.check(file, told, dataclasses.replace(_KNOWN, **(other or {})), offline=True)


def test_a_file_from_the_known_place_is_genuine() -> None:
    _check()


@pytest.mark.parametrize(
    "other",
    [
        {"repository": "pytest-dev/iniconfig2"},
        # 이름은 같아도 다시 만든 저장소와 다른 주인은 번호가 다르다.
        {"repository_id": "66012564"},
        {"owner_id": "8897584"},
        {"workflow": "release.yml"},
        {"ref": "refs/heads/main"},
        {"environment": "pypi"},
        {"environment": "pypi-uploa"},
    ],
    ids=lambda other: "-".join(other),
)
def test_a_file_from_elsewhere_is_refused(other: dict[str, str]) -> None:
    with pytest.raises(proof.NotGenuine):
        _check(other=other)


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    changed = bytearray(_WHEEL.read_bytes())
    changed[-1] ^= 1
    file = tmp_path / _WHEEL.name
    file.write_bytes(changed)
    with pytest.raises(proof.NotGenuine):
        _check(file)
    # 내용이 같아도 다른 이름으로는 받지 않는다. 옛 버전을 새 버전이라고 할 수 없다.
    renamed = tmp_path / "iniconfig-9.9.9-py3-none-any.whl"
    shutil.copy(_WHEEL, renamed)
    with pytest.raises(proof.NotGenuine):
        _check(renamed)


def test_a_changed_proof_is_refused() -> None:
    told = json.loads(_TOLD)
    [attestation] = told["attestation_bundles"][0]["attestations"]
    kept = json.dumps(attestation)
    envelope, material = attestation["envelope"], attestation["verification_material"]
    cases: list[tuple[dict[str, Any], str, Any]] = [
        (envelope, "signature", "MEUCIQ" + envelope["signature"][6:][::-1]),
        (envelope, "statement", envelope["statement"][:-4] + "fQ=="),
        (material, "transparency_entries", []),
        (material, "certificate", material["certificate"][:-8] + "AAAAAAA="),
    ]
    for part, name, value in cases:
        before = part[name]
        assert before != value
        part[name] = value
        with pytest.raises(proof.NotGenuine):
            _check(told=json.dumps(told).encode())
        part[name] = before
    assert json.dumps(attestation) == kept
    _check(told=json.dumps(told).encode())
    for nothing in (b"", b"{}", b"[]", b'{"version": 1, "attestation_bundles": []}'):
        with pytest.raises(proof.NotGenuine):
            _check(told=nothing)


# --- 패키지에 적힌 방법 ---

_HASH = "--hash=sha256:" + "a" * 64


@pytest.mark.parametrize(
    "line",
    [
        "requests==2.0",
        f"requests>=2.0 {_HASH}",
        f"requests @ https://example.com/x.whl {_HASH}",
        f"https://example.com/x.whl {_HASH}",
        f"git+https://example.com/x {_HASH}",
        f"-e . {_HASH}",
        "--index-url https://example.com/",
        "--extra-index-url https://example.com/",
        "--find-links /tmp",
        "-r other.txt",
        f"--trusted-host example.com requests==2.0 {_HASH}",
        f"requests==2.0 {_HASH} --global-option=x",
        f"requests==2.0 ; import os {_HASH}",
        "requests==2.0 --hash=md5:" + "a" * 32,
        f"requests[security]==2.0 {_HASH}",
        f"../x==1 {_HASH}",
    ],
)
def test_only_pinned_libraries_are_read(line: str) -> None:
    with pytest.raises(ValueError):
        read_pins(f"idna==3.0 {_HASH}\n{line}\n")


def test_pinned_libraries_are_written_again() -> None:
    first = f"idna==3.0 \\\n    {_HASH} \\\n    {_HASH}"
    second = f"cffi==1.0 ; python_version < '3.12' {_HASH}"
    assert read_pins(f"# 주석\n{first}\n{second}\n") == [
        f"idna==3.0 {_HASH} {_HASH}",
        f'cffi==1.0 ; python_version < "3.12" {_HASH}',
    ]


def test_a_version_that_does_not_fit_says_why(tmp_path: Path) -> None:
    shelf = Shelf(tmp_path / "shelf")
    cases: list[tuple[dict[str, Any], str]] = [
        ({"contract": 2, "commands": None}, "too_new"),
        ({"python": ">=9"}, "python"),
        ({"requirements": "nowhere.txt"}, "too_old"),
        ({"commands": {"version": [], "screen": ["ui"]}}, "too_old"),
        ({"python": "아무거나"}, "too_old"),
    ]
    for i, (manifest, why) in enumerate(cases):
        shelf.put(f"1.{i}", **manifest)
        with pytest.raises(DoesNotFit) as caught:
            read(shelf.folder / f"automaticetl-1.{i}-py3-none-any.whl", ETL)
        assert caught.value.why == why
    with zipfile.ZipFile(tmp_path / "empty.whl", "w"):
        pass
    with pytest.raises(DoesNotFit):
        read(tmp_path / "empty.whl", ETL)


def test_the_screen_and_the_keeper_know_the_same_extensions() -> None:
    assert set(get_args(ExtensionKey)) == set(EXTENSIONS) == set(EXTENSION_ACCOUNTS)


# --- 놓는 쪽만 따로 ---


class Bench:
    """이미 하나를 놓아 둔 놓는 쪽. 켜는 쪽은 시험이 대신한다."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        for name in ("install/kept/etl/0.3.0", "programs/etl/0.3.0-1/bin", "etl"):
            (folder / name).mkdir(parents=True)
        (folder / "programs" / "etl" / "0.3.0-1" / "bin" / "python").touch()
        program = Program(version="0.3.0", folder="0.3.0-1", check=["--version"], screen=["ui"])
        now = install.Installed(
            sha256="", released_at="", python=place.this_python(), program=program
        )
        self.record = folder / "install" / "etl.json"
        self.record.write_text(json.dumps({"now": now.model_dump()}))
        self.wish = folder / "programs" / "etl.json"
        self.done = folder / "etl" / "done.json"
        write(self.wish, Wish(serial=1, program=program))
        self.installer = install.Installer(ETL, folder)

    def remove(self, *, late: bool = False) -> bool:
        return self.installer.remove(time.monotonic() + (-1 if late else 5), forget=False)

    def settled(self) -> dict[str, Any]:
        wait_for(lambda: self.installer.status()["step"] is None, "하던 일")
        return self.installer.status()

    def say_done(self) -> None:
        """적힌 대로 했다고 답한다."""
        wait_for(lambda: self._asked().serial > 1, "켜는 쪽에 시키기")
        write(self.done, Done(serial=self._asked().serial, ok=True))

    def _asked(self) -> Wish:
        wish = read_told(self.wish, Wish)
        assert wish is not None
        return wish


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[Bench]:
    made = Bench(tmp_path / "extensions")
    yield made
    made.installer.finish()


def test_a_late_order_is_not_carried_out(bench: Bench) -> None:
    assert not bench.remove(late=True)
    told = bench.installer.status()
    assert (told["step"], told["version"]) == (None, "0.3.0")
    assert not json.loads(bench.record.read_text())["busy"]


def test_giving_up_does_not_hold_up_others(bench: Bench) -> None:
    going, enough = threading.Event(), threading.Event()

    def stuck() -> None:
        going.set()
        enough.wait(20)
        raise Stopped

    assert bench.installer._begin("fetching", stuck)
    going.wait(5)
    cancel = threading.Thread(target=bench.installer.cancel)
    cancel.start()
    started = time.monotonic()
    assert not bench.remove()
    assert bench.installer.status()["step"] == "fetching"
    assert time.monotonic() - started < 2
    assert cancel.is_alive()
    enough.set()
    cancel.join(5)
    assert bench.installer.status()["step"] is None


def test_a_full_disk_does_not_block_what_comes_next(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "시험")

    with monkeypatch.context() as patch:
        patch.setattr(install, "write", full)
        assert bench.remove()
        told = bench.settled()
        assert (told["version"], told["failure"]) == ("0.3.0", "no_space")
    assert bench.remove()
    bench.say_done()
    told = bench.settled()
    assert (told["version"], told["failure"]) == (None, None)


@pytest.mark.parametrize("trick", ["nothing", "pipe", "link", "endless"])
def test_the_extension_cannot_keep_itself_from_being_removed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, trick: str
) -> None:
    monkeypatch.setattr(install, "_TRY_LIMIT_S", 1.0)
    match trick:
        case "pipe":
            os.mkfifo(bench.done)
        case "link":
            elsewhere = bench.folder / "elsewhere"
            write(elsewhere, Done(serial=2, ok=True))
            bench.done.symlink_to(elsewhere)
        case "endless":
            bench.done.write_text(" " * (1024 * 1024) + '{"serial": 2, "ok": true}')
    assert bench.remove()
    told = bench.settled()
    assert (told["version"], told["failure"]) == (None, "not_stopped")
    assert not list((bench.folder / "programs" / "etl").iterdir())


def test_a_tool_is_ended_with_everything_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    stop = threading.Event()
    seen = tmp_path / "pids"
    command = f"touch $TMPDIR/part; sleep 600 & echo $$ $! > {seen}.new; mv {seen}.new {seen}; wait"

    def give_up() -> None:
        wait_for(seen.exists, "켜기")
        stop.set()

    other = threading.Thread(target=give_up)
    other.start()
    with pytest.raises(Stopped):
        place._run(["sh", "-c", command], tmp_path, stop)
    other.join()
    for pid in map(int, seen.read_text().split()):
        wait_for(lambda pid=pid: not _is_alive(pid), "끝나기")  # type: ignore[misc]
    assert not list(place.temporary_folder().iterdir())


# --- 서버에서 ---

_PATH = "/v1/admin/extensions"


class Office:
    """확장을 설치할 관리자."""

    def __init__(self, server: Server) -> None:
        self.server = server
        self.shelf = Shelf(server.home.parent / f"{server.home.name}-shop")
        server.program = [str(self.shelf.code)]
        server.start()
        self.device: Device = server.register()

    def told(self) -> dict[str, Any]:
        [one] = self.server.ask(_PATH)["extensions"]
        assert one["why"] is None
        found: dict[str, Any] = one
        return found

    def do(self, what: str) -> dict[str, Any]:
        return self.server.ask(f"{_PATH}/etl/{what}", {})

    def settled(self) -> dict[str, Any]:
        wait_for(lambda: self.told()["step"] is None, "하던 일")
        return self.told()

    def look(self) -> dict[str, Any]:
        self.do("look")
        return self.settled()

    def change(self, what: str, **change: Any) -> tuple[int, dict[str, Any]]:
        return self.server.change(
            self.device, action=f"extension.{what}", extension="etl", **change
        )

    def allow(self, **offer: Any) -> tuple[int, dict[str, Any]]:
        return self.change("install", version=offer["version"], sha256=offer["sha256"])

    def install(self) -> dict[str, Any]:
        """찾은 것을 허락하고 끝나기를 기다린다."""
        offer = self.look()["offer"]
        assert offer, self.told()
        status, answer = self.allow(**offer)
        assert status == 200, answer
        return self.settled()

    def running(self) -> dict[str, Any]:
        """켜질 때까지 기다린다. 관리하는 프로세스가 다시 켜지는 동안에는 답이 없을 수 있다."""
        wait_for(
            lambda: self.server.ask(_PATH)["extensions"][0].get("state") == "running", "확장 켜기"
        )
        return self.told()

    def visit(self, **asked: str) -> dict[str, Any]:
        """확장의 화면을 연다. 확장이 자기 자리에서 본 것을 알려 준다."""
        url = self.do("open")["url"]
        told: dict[str, Any] = json.loads(
            re.findall("<p id=told>(.*)</p>", _get(f"{url}&{urlencode(asked)}"))[0]
        )
        return told

    @property
    def data(self) -> Path:
        return self.server.home / "extensions" / "etl" / "data"


def _get(url: str) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=20) as answer:
        text: str = answer.read().decode()
        return text


@pytest.fixture
def office(new_server: Callable[[], Server]) -> Office:
    return Office(new_server())


def test_an_extension_is_installed_updated_and_removed(office: Office) -> None:
    first = office.told()
    assert (first["version"], first["state"], first["offer"]) == (None, "none", None)
    assert office.look()["failure"] == "no_release"

    sha256 = office.shelf.put("0.3.0")
    offer = office.look()["offer"]
    assert (offer["version"], offer["sha256"], offer["trial"]) == ("0.3.0", sha256, False)
    # 찾아 두기만 해서는 놓지 않는다. 본 것과 다른 것을 허락해도 놓지 않는다.
    assert office.told()["version"] is None
    for other in ({"version": "0.3.1"}, {"sha256": "0" * 64}):
        status, answer = office.allow(**{**offer, **other})
        assert (status, answer["error"]["code"]) == (409, "conflict")
    assert office.told()["version"] is None
    assert office.allow(**offer)[0] == 200
    done = office.settled()
    assert (done["version"], done["before"], done["failure"]) == ("0.3.0", None, None)
    office.running()
    assert office.visit()["version"] == "0.3.0"

    # 최신이면 그렇다고 하고, 새것이 나오면 쓰던 것을 남긴 채 바꾼다.
    assert office.look()["checked_at"]
    office.shelf.put("0.4.0")
    done = office.install()
    assert (done["version"], done["before"]) == ("0.4.0", "0.3.0")
    office.running()
    assert office.visit()["version"] == "0.4.0"
    assert office.change("go_back", version="0.2.0")[0] == 409
    assert office.change("go_back", version="0.3.0")[0] == 200
    done = office.settled()
    assert (done["version"], done["before"]) == ("0.3.0", None)
    office.running()
    assert office.visit()["version"] == "0.3.0"
    # 쓰지 않는 버전은 디스크에 남기지 않는다.
    programs = office.server.home / "extensions" / "programs" / "etl"
    assert len(list(programs.iterdir())) == 1

    # 프로그램만 지우면 자료는 남고, 다시 설치하면 이어서 쓴다.
    assert (office.data / "history").exists()
    assert office.change("remove", forget=False)[0] == 200
    gone = office.settled()
    assert (gone["version"], gone["state"]) == (None, "none")
    assert not list(programs.iterdir())
    assert (office.data / "history").exists()
    assert office.change("remove", forget=False)[0] == 409
    assert office.install()["version"] == "0.4.0"
    office.running()
    assert office.change("remove", forget=True)[0] == 200
    assert office.settled()["state"] == "none"
    assert {one.name for one in office.data.parent.iterdir()} == {"ask.sock", "done.json"}

    # 거절한 것은 기록에 없고, 허락한 것만 남는다.
    office.server.stop()
    kept = "SELECT what || coalesce(' ' || (detail ->> 'version'), '') AS line"
    where = "FROM access.grant_history WHERE what LIKE 'extension.%' ORDER BY history_id"
    assert read_stopped(office.server, f"{kept} {where}") == [
        "extension.install 0.3.0",
        "extension.install 0.4.0",
        "extension.go_back 0.3.0",
        "extension.remove",
        "extension.install 0.4.0",
        "extension.remove",
    ]


def test_a_version_that_does_not_run_changes_nothing(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    for i, how in enumerate(("broken", "other version")):
        office.shelf.put(f"0.4.{i}", how)
        done = office.install()
        assert (done["version"], done["failure"]) == ("0.3.0", "not_starting")
        assert office.running()["before"] is None
        assert office.visit()["version"] == "0.3.0"
    # 까닭은 터미널에 남는다.
    said = office.server.output.read_text()
    assert "시험 삼아 켜지지 않는다" in said
    assert "autoetl 0.0.1" in said
    # 실패한 까닭은 치울 수 있다.
    assert office.do("cancel")["failure"] is None


def test_a_forged_version_stops_everything(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.shelf.put("0.4.0", "forged")
    done = office.look()
    # 진짜인 아래 버전으로 넘어가지 않고 알린다.
    assert (done["offer"], done["failure"]) == (None, "not_genuine")
    assert "0.4.0" in office.server.output.read_text()


def test_only_versions_that_fit_are_offered(office: Office) -> None:
    office.shelf.put("0.5.0", contract=2)
    assert office.look()["failure"] == "needs_update"
    office.shelf.put("0.4.0")
    done = office.look()
    skipped = {"version": "0.5.0", "why": "too_new"}
    assert (done["offer"]["version"], done["skipped"], done["failure"]) == ("0.4.0", skipped, None)
    office.do("cancel")
    told = office.told()
    assert (told["offer"], told["skipped"]) == (None, None)

    # 쓰는 것이 있으면, 더 새것이 맞지 않는 것은 틀린 것이 아니다.
    office.install()
    office.shelf.put("0.6.0", python=">=9")
    done = office.look()
    skipped = {"version": "0.6.0", "why": "python"}
    assert (done["skipped"], done["failure"], done["checked_at"]) == (skipped, None, None)

    office.shelf.feel("offline")
    assert office.look()["failure"] == "network"
    assert "pypi.example" in office.server.output.read_text()


def test_a_withdrawn_version_is_told(office: Office) -> None:
    office.shelf.put("0.3.0b2")
    offer = office.look()["offer"]
    assert offer["trial"]
    office.allow(**offer)
    office.settled()
    office.shelf.withdraw("0.3.0b2")
    done = office.look()
    assert (done["withdrawn"], done["offer"], done["version"]) == (True, None, "0.3.0b2")
    office.shelf.put("0.3.0")
    done = office.install()
    assert (done["withdrawn"], done["version"]) == (False, "0.3.0")


def test_installing_can_be_given_up(office: Office) -> None:
    office.shelf.put("0.3.0")
    offer = office.look()["offer"]
    office.shelf.feel("slow")
    assert office.allow(**offer)[0] == 200
    assert office.told()["step"] == "fetching"
    # 한 번에 하나씩만 한다.
    assert office.allow(**offer)[0] == 409
    done = office.do("cancel")
    assert (done["step"], done["version"], done["failure"]) == (None, None, None)
    assert not list((office.server.home / "extensions" / "programs" / "etl").iterdir())

    # 하던 중에 꺼지면 다시 켰을 때 그렇게 알린다.
    offer = office.look()["offer"]
    office.allow(**offer)
    office.server.stop()
    office.shelf.feel("")
    office.server.start()
    assert office.told()["failure"] == "interrupted"
    assert office.install()["version"] == "0.3.0"


def test_an_extension_that_dies_does_not_take_the_server(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    first = office.do("open")["url"]
    with pytest.raises((OSError, ValueError)):
        _get(f"{first}&die=1")
    # 스스로 다시 켜지고, 앞의 토큰으로는 열리지 않는다. 포트는 그대로다.
    wait_for(lambda: office.told()["state"] == "starting", "죽은 것 알기")
    office.running()
    second = office.do("open")["url"]
    assert first != second
    assert first.split("?")[0] == second.split("?")[0]
    with pytest.raises(urllib.error.HTTPError):
        _get(first)
    assert office.server.call("/v1/health")[0] == 200

    # 관리하던 프로세스가 죽어도 확장이 홀로 남지 않는다.
    runner, program, *_ = pids_of(office.server, "automaticdb.extension.run")
    os.kill(runner, signal.SIGKILL)
    wait_for(lambda: not _is_alive(program), "남은 확장 끄기")
    office.running()


def test_nothing_an_extension_started_is_left_behind(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()

    def started() -> list[int]:
        office.running()
        found: list[int] = office.visit(spawn="1")["spawn"]
        assert all(map(_is_alive, found))
        return found

    def gone(found: list[int]) -> None:
        wait_for(lambda: not any(map(_is_alive, found)), "딸린 것까지 끝나기")

    first = started()
    assert office.do("stop")["state"] == "stopped"
    gone(first)
    office.do("start")
    second = started()
    if sys.platform == "linux":
        # 혼자 죽어도 마찬가지다. macOS에서는 따로 떨어져 나간 것을 찾을 수 없다.
        with pytest.raises((OSError, ValueError)):
            office.visit(die="1")
        gone(second)
        second = started()
    assert office.change("remove", forget=False)[0] == 200
    assert office.settled()["failure"] is None
    gone(second)


def test_a_version_that_was_refused_is_tried_again(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    office.server.stop()
    # 켜 보았는데 안 되었다고 적혀 있어도, 다시 켜면 한 번 더 해 본다.
    trouble = office.data / "not now"
    trouble.touch()
    done = office.data.parent / "done.json"
    done.write_text(done.read_text().replace("true", "false"))
    office.server.start()
    wait_for(lambda: office.told()["state"] == "failed", "켜 보기")
    assert "시험 삼아 켜지지 않는다" in office.server.output.read_text()
    trouble.unlink()
    office.do("start")
    office.running()


def test_saved_data_is_deleted_even_if_it_is_locked(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    locked = office.data / "locked"
    (locked / "inner").mkdir(parents=True)
    (locked / "inner" / "file").touch()
    if DEDICATED:
        for path in (locked, locked / "inner", locked / "inner" / "file"):
            shutil.chown(path, EXTENSION_ACCOUNTS["etl"])
    (locked / "inner").chmod(0o500)
    locked.chmod(0)
    assert office.change("remove", forget=True)[0] == 200
    assert office.settled()["failure"] is None
    assert not office.data.exists()


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def test_an_extension_that_keeps_dying_is_left_alone(office: Office) -> None:
    office.shelf.put("0.3.0", "dies")
    office.install()
    wait_for(lambda: office.told()["state"] == "failed", "그만두기")
    assert office.server.call(f"{_PATH}/etl/open", {})[0] == 503
    assert office.do("start")["state"] == "starting"
    assert "etl/log" in office.server.output.read_text()


def test_a_stopped_extension_stays_stopped(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    url = office.do("open")["url"]
    assert office.do("stop")["state"] == "stopped"
    with pytest.raises(OSError):
        _get(url)
    office.server.stop()
    office.server.start()
    wait_for(lambda: office.told()["state"] == "stopped", "켠 뒤에도 멈춰 있기")
    # 업데이트해도 사람이 켤 때까지는 켜지 않는다.
    office.shelf.put("0.4.0")
    assert office.install()["version"] == "0.4.0"
    assert office.told()["state"] == "stopped"
    office.do("start")
    office.running()
    assert office.visit()["version"] == "0.4.0"


def test_a_changed_python_is_made_up_for(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    office.server.stop()
    # 환경을 만든 파이썬이 다른 것으로 바뀌었다. 인터넷 없이 다시 만든다.
    record = office.server.home / "extensions" / "install" / "etl.json"
    kept = record.read_text()
    assert os.path.realpath(sys.executable) in kept
    record.write_text(kept.replace(os.path.realpath(sys.executable), "/old/python"))
    office.shelf.feel("offline")
    office.server.start()
    assert office.settled()["broken"] is False
    office.running()
    assert office.visit()["version"] == "0.3.0"

    # 받아 둔 것도 없으면 알리고, 같은 버전을 다시 설치하게 한다.
    office.server.stop()
    record.write_text(record.read_text().replace(os.path.realpath(sys.executable), "/old/python"))
    shutil.rmtree(office.server.home / "extensions" / "install" / "kept")
    office.shelf.feel("")
    office.server.start()
    broken = office.settled()
    assert (broken["broken"], broken["failure"]) == (True, "python_changed")
    done = office.install()
    assert (done["version"], done["broken"], done["failure"]) == ("0.3.0", False, None)


def test_only_an_admin_with_a_passkey_changes_extensions(office: Office) -> None:
    server = office.server
    office.shelf.put("0.3.0")
    offer = office.look()["offer"]
    change = {
        "action": "extension.install",
        "extension": "etl",
        "version": offer["version"],
        "sha256": offer["sha256"],
    }
    asked = server.ask("/v1/admin/confirmations", {"change": change})
    path = f"/v1/admin/confirmations/{asked['confirmation_id']}"
    stranger = Device(server.origin)
    stranger.register(asked["options"] | {"user": {"id": "AAAA"}})
    status, answer = server.call(path, {"credential": stranger.sign(asked["options"])})
    assert (status, answer["error"]["code"]) == (403, "not_confirmed"), answer
    assert office.told()["version"] is None
    for wrong in ({"extension": "../etl"}, {"version": "1; rm"}, {"sha256": "x"}, {"url": "x"}):
        assert server.call("/v1/admin/confirmations", {"change": {**change, **wrong}})[0] == 400

    server.stop()
    editor = "UPDATE access.account SET role = 'editor' RETURNING role"
    assert read_stopped(server, editor) == ["editor"]
    server.start()
    assert server.call(_PATH)[0] == 403
    for what in ("look", "cancel", "start", "stop", "open"):
        assert server.call(f"{_PATH}/etl/{what}", {})[0] == 403
    assert server.call("/v1/admin/confirmations", {"change": change})[0] == 403
    server.login = {}
    assert server.call(_PATH)[0] == 401
    assert server.call(f"{_PATH}/etl/look", {})[0] == 401


def test_the_extension_sees_only_its_own_place(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    home = office.server.home
    told = office.visit(write=str(office.data))
    assert told["write"]
    names = set(told["names"])
    assert {"HOME", "TMPDIR", "AUTOETL_UI_TOKEN"} <= names
    # 켠 사람의 환경 변수는 물려받지 않는다.
    assert not [name for name in names if name.startswith("AUTOMATICDB") or "PROXY" in name.upper()]
    if not DEDICATED and sys.platform != "darwin":
        return
    for closed in ("postgres", "keys", "extensions/install", "extensions/order", "ai"):
        told = office.visit(list=str(home / closed), write=str(home / closed))
        assert not told["list"] and not told["write"], closed
    for file in (*(home / "keys").iterdir(), home / "postgres" / "data" / "PG_VERSION"):
        # 자기 폴더로 이어 붙여서도 읽지 못한다.
        told = office.visit(read=str(file), link=str(file))
        assert not told["read"] and not told["link"], file
    # 전용 계정에서는 DB의 소켓에 닿을 수 있고, 누구인지는 DB가 계정을 보고 가린다.
    database = () if DEDICATED else (home / "run" / ".s.PGSQL.5432",)
    for line in (home / "extensions" / "order" / "order.sock", *database):
        assert line.is_socket()
        assert not office.visit(connect=str(line))["connect"], line
    programs = home / "extensions" / "programs"
    [program] = (programs / "etl").iterdir()
    for folder in (programs, programs / "etl", program, program / "bin", home / "extensions"):
        assert not office.visit(write=str(folder))["write"]


@pytest.mark.skipif(not DEDICATED, reason="전용 계정 방식에만 있는 경계다")
def test_each_side_reaches_only_what_it_needs(office: Office) -> None:
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    etl = EXTENSION_ACCOUNTS["etl"]
    assert office.visit()["uid"] == pwd.getpwnam(etl).pw_uid
    folder = office.server.home / "extensions"
    knock = """
import socket, sys
for path in sys.argv[1:]:
    with socket.socket(socket.AF_UNIX) as line:
        try:
            line.connect(path)
        except OSError:
            continue
        print(path)
"""
    install, order, run = (
        str(folder / place) for place in ("install/ask.sock", "order/order.sock", "etl/ask.sock")
    )
    for account, expected in {
        WEB: [install, run],
        KEEPER: [order],
        INSTALL_ACCOUNT: [install, order],
        etl: [run],
        "nobody": [],
    }.items():
        answer = run_python(account, knock, install, order, run)
        assert answer.stdout.splitlines() == expected, account
    # 놓는 쪽은 확장이 저장한 것을 읽지 못한다.
    listing = run_python(
        INSTALL_ACCOUNT, "import os, sys; os.listdir(sys.argv[1])", str(office.data)
    )
    assert "PermissionError" in listing.stderr


def test_a_trial_leaves_extensions_alone(office: Office) -> None:
    """업데이트가 새 버전을 시험하느라 켰을 때."""
    office.shelf.put("0.3.0")
    office.install()
    office.running()
    folder = office.server.home / "extensions"
    office.server.stop()
    before = {path: path.stat().st_mtime_ns for path in folder.rglob("*.json")}
    (folder / "etl" / "data" / "history").unlink()
    for module, words in (("run", ["etl"]), ("install", [])):
        with subprocess.Popen(
            [sys.executable, "-m", f"automaticdb.extension.{module}", *words, str(folder), "trial"],
            stdin=subprocess.PIPE,
            env={**os.environ, "HOME": str(folder / "install" / "home")},
        ) as process:
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(3)
            process.terminate()
            assert process.wait(20) == 0
    assert {path: path.stat().st_mtime_ns for path in folder.rglob("*.json")} == before
    assert not (folder / "etl" / "data" / "history").exists()
