"""새 버전을 받아 시험해 보고, 켜지면 바꾸고 다시 켠다.

1. 새 버전을 따로 풀고 필요한 것을 받는다. 서버는 그대로 돈다.
2. 서버를 잠시 멈춘다. 새 버전이 DB의 표를 고치면 데이터를 복사해 둔다.
3. 푼 자리에서 새 버전을 켜 본다. 포트를 아무도 모르므로 이때 들어오는 데이터는 없다.
4. 켜지면 프로그램을 바꾸고(checkout.py) 복사본을 지운다. 안 되면 둘 다 되돌린다.
5. 멈춰 둔 서버가 폴더에 있는 버전으로 다시 켜진다.

어느 때에 꺼져도 데이터를 잃지 않는다. 복사본이 있는 동안에는 그것이 진짜이고, 다음에 켤 때
되돌린다. 복사본은 새 버전이 밖에서 데이터를 받기 전에 지운다. 멈춘 동안에는 데이터 폴더도 이쪽이
잠그므로, 다른 곳에 받은 프로그램이 같은 데이터로 켜지지 않는다.

프로그램을 바꾼 뒤에는 이 모듈이 쓰는 것을 새로 불러오지 않는다. 폴더에는 이미 새 버전이 있다.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any

from automaticdb import dbsetup
from automaticdb.checkout import STAGING, Checkout, NotUndone, find_uv, shorten
from automaticdb.errors import SetupError
from automaticdb.layout import Layout, find_layout
from automaticdb.postgres import child_environment, find_binaries, wait_until_off
from automaticdb.process import ask_health, sync_folder
from automaticdb.program import PACKAGE, PLAN, UPDATE_LOCK, USE_LOCK, find_checkout, hold
from automaticdb.supervisor import (
    PAUSE,
    SETTING_PREFIX,
    account_options,
    only_one,
    run_as,
    running,
    stop_leftover,
)

_BRANCH = "main"
_PAUSE_LIMIT_S = 120.0
_BACK_LIMIT_S = 180.0
#: 복사하고도 이만큼은 남아야 한다.
_SPARE_BYTES = 256 * 1024 * 1024
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def update(home: Path | None) -> int:
    root = _find_root()
    layout = find_layout(home)
    # 멈춰 둔 서버는 이것이 풀리면 다시 켜진다. 이쪽이 갑자기 죽어도 풀린다.
    lock = hold(UPDATE_LOCK, alone=True)
    if lock is None:
        raise SetupError("다른 업데이트가 진행 중입니다.")
    work = _Work(Checkout(root, find_uv(), [lock]), layout)
    for number in _SIGNALS:
        signal.signal(number, work.on_signal)
    trouble = None
    try:
        if not work.find_new():
            work.check_server()
            _tell("이미 최신 버전입니다.")
            return 0
        work.run()
    except KeyboardInterrupt:
        trouble = "업데이트를 중단했습니다."
    except (SetupError, OSError) as error:
        trouble = str(error)
    finally:
        os.close(lock)
    for number in _SIGNALS:
        signal.signal(number, signal.SIG_DFL)
    return _report(work, trouble)


def _find_root() -> Path:
    root = find_checkout()
    if root is None or not (Path(sys.prefix) / "pyvenv.cfg").exists():
        raise SetupError(
            "GitHub에서 `git clone`으로 받은 폴더에서 실행할 때만 업데이트할 수 있습니다.\n"
            "다른 방법으로 설치했으면 같은 방법으로 새 버전을 다시 설치하세요."
        )
    if os.geteuid() == 0 and root.stat().st_uid != 0:
        # 관리자로 고치면 주인이 고칠 수 없는 파일이 남는다.
        raise SetupError(
            f"관리자 권한으로 업데이트하려면 폴더의 소유자도 관리자여야 합니다: {root}\n"
            f"`sudo chown -R root {root}`로 바꾼 뒤 다시 실행하세요."
        )
    if not os.access(root, os.W_OK):
        raise SetupError(f"이 폴더를 바꿀 권한이 없습니다: {root}")
    return root


def _tell(text: str) -> None:
    """터미널이 닫혀 알릴 곳이 없어도 하던 일은 이어 간다."""
    with contextlib.suppress(OSError):
        print(text, flush=True)


@dataclass
class _Work:
    checkout: Checkout
    layout: Layout
    old: str = ""
    new: str = ""
    #: 멈춘 서버. 실행 중이 아니었으면 None.
    paused: dict[str, Any] | None = None
    must_rebuild_llama: bool = False
    has_begun: bool = False
    #: 업데이트하기 전으로 다 되돌리지 못했다.
    is_broken: bool = False
    #: 그만두라는 신호를 받았다.
    is_asked_to_stop: bool = False
    #: 신호를 받은 자리에서 바로 그만두어도 된다. 시험을 켠 뒤로는 끝내는 차례가 있다.
    can_stop_at_once: bool = True

    def on_signal(self, _number: int, _frame: FrameType | None) -> None:
        # Ctrl+C를 여러 번 눌러도, 되돌리던 일은 마친다.
        was_asked, self.is_asked_to_stop = self.is_asked_to_stop, True
        if self.can_stop_at_once and not was_asked:
            raise KeyboardInterrupt

    # 새 버전 찾기

    def find_new(self) -> bool:
        """새 버전이 있으면 참."""
        git, root = self.checkout.git, self.checkout.root
        branch = git("branch", "--show-current").strip()
        if branch != _BRANCH:
            raise SetupError(
                f"{_BRANCH} 브랜치에서만 업데이트할 수 있습니다. 지금은 {branch or '브랜치 밖'}"
                f"입니다: {root}"
            )
        git(
            *("fetch", "--quiet", "--no-tags", "origin", _BRANCH),
            failure="새 버전을 확인하지 못했습니다. 인터넷 연결을 확인하세요.",
        )
        self.old = git("rev-parse", "HEAD").strip()
        self.new = git("rev-parse", "FETCH_HEAD").strip()
        counts = git("rev-list", "--left-right", "--count", f"{self.old}...{self.new}")
        ahead, behind = map(int, counts.split())
        if not behind:
            return False
        if ahead:
            raise SetupError(
                f"이 폴더에만 있는 커밋이 {ahead}개 있어 업데이트하지 않았습니다: {root}\n"
                f"`git log origin/{_BRANCH}..`로 확인하세요."
            )
        titles = git("log", "--format=%s", f"{self.old}..{self.new}").splitlines()
        _tell("새 버전이 있습니다.\n" + "\n".join(shorten(titles)))
        return True

    def check_server(self) -> None:
        """새 버전을 직접 받아 두고 서버는 다시 시작하지 않았으면 알린다."""
        server = self._find_server()
        if server is not None and server.get("commit", "") not in (None, self.old):
            raise SetupError(
                "프로그램은 최신 버전이지만 실행 중인 서버는 이전 버전입니다.\n"
                "`automaticdb stop`으로 종료하고 `automaticdb start`로 다시 실행하세요."
            )

    def _find_server(self) -> dict[str, Any] | None:
        """이 데이터 폴더로 실행 중인 서버. 이 폴더의 프로그램이 아니면 멈춘다."""
        server = running(self.layout)
        if server is not None and server.get("program", str(PACKAGE)) != str(PACKAGE):
            raise SetupError(
                "이 데이터로 실행 중인 서버는 다른 폴더에 있는 프로그램입니다: "
                f"{server['program']}\n그 폴더에서 업데이트하세요."
            )
        return server

    # 설치

    def run(self) -> None:
        self.checkout.check_clean(self.old, self.new)
        self._look_at_server()
        self.has_begun = True
        with self._staging() as place:
            _tell("필요한 파일을 받고 있습니다.")
            fresh_postgres = self._unpack(place)
            # 받는 동안에 껐거나 다르게 켰을 수 있다.
            server, binaries = self._look_at_server()
            if server is not None:
                _tell("서버를 잠시 멈추고 새 버전이 실행되는지 확인합니다.")
            with self._pausing(server), self._alone():
                self._replace(place, binaries, server, fresh_postgres)

    def _look_at_server(self) -> tuple[dict[str, Any] | None, Path]:
        """실행 중인 서버와, 그 서버가 쓰는 PostgreSQL."""
        server = self._find_server()
        if server is not None and "arguments" not in server:
            raise SetupError(
                "실행 중인 서버는 스스로 다시 시작하지 못하는 이전 버전입니다.\n"
                "`automaticdb stop`으로 종료하고 `automaticdb start`로 다시 실행하세요. "
                "그다음부터는 `automaticdb update`로 업데이트할 수 있습니다."
            )
        if server is not None:
            _use_settings_of(server)
        return server, find_binaries()

    @contextlib.contextmanager
    def _staging(self) -> Iterator[Path]:
        """새 버전을 풀 자리."""
        if STAGING.exists():
            shutil.rmtree(STAGING)
        STAGING.mkdir()
        try:
            yield STAGING / "program"
        finally:
            # 되돌리지 못했으면 이전 PostgreSQL이 여기에 남아 있다.
            if not PLAN.exists():
                shutil.rmtree(STAGING, ignore_errors=True)

    def _unpack(self, place: Path) -> Path | None:
        """새 버전을 풀고 켤 수 있게 갖춘다. PostgreSQL도 새로 받았으면 그 폴더를 돌려준다."""
        archive = place.with_suffix(".tar")
        self.checkout.git("archive", "--format=tar", f"--output={archive}", self.new)
        with tarfile.open(archive) as bundle:
            bundle.extractall(place, filter="data")
        environment = place / ".venv"
        # 지금 쓰는 파이썬으로 만든다. 새 버전이 쓸 수 없는 것이면 uv가 맞는 것으로 바꾼다.
        python = Path(sys.executable).resolve()
        self.checkout.run(
            *(self.checkout.uv, "venv", "--no-project", "--python", python, environment),
            cwd=place,
            failure="파이썬 환경을 만들지 못했습니다.",
        )
        self.checkout.install(place, environment)
        package = place / "src" / "automaticdb"
        for name in ("_postgres", "_llama"):
            if (PACKAGE / name).is_dir():
                (package / name).symlink_to(PACKAGE / name)
        has_llama = (PACKAGE / "_llama" / "llama-server").is_file()
        self.must_rebuild_llama = has_llama and _differs(
            self.checkout.root, place, "tools/build_llama.py"
        )
        if self.layout.dedicated:
            # 새 버전이 계정을 더 쓰면 만든다. 있는 계정은 그대로 둔다.
            made = self.checkout.run(
                *(environment / "bin" / "python", "-m", "automaticdb", "setup-accounts"),
                cwd=place,
                failure="전용 계정을 만들지 못했습니다.",
            )
            for line in made.splitlines():
                if "만들었습니다" in line:
                    _tell(line)
        return self._fetch_postgres(place, package / "_postgres")

    def _fetch_postgres(self, place: Path, folder: Path) -> Path | None:
        """받아 쓰는 PostgreSQL이 새 버전의 것과 다르면 새로 받는다."""
        if not folder.is_symlink():
            return None
        tool = place / "tools" / "fetch_postgres.py"
        wanted = re.search(r'^VERSION = "([0-9.]+)', tool.read_text(encoding="utf-8"), re.M)
        has = self.checkout.run(
            *(folder / "bin" / "postgres", "--version"),
            cwd=place,
            failure="지금 쓰는 PostgreSQL의 버전을 알 수 없습니다.",
        ).split()
        if wanted is None or wanted[1] in has:
            return None
        folder.unlink()
        _tell(f"PostgreSQL {wanted[1]}을 받고 있습니다(약 460MB).")
        self.checkout.run(
            *(place / ".venv" / "bin" / "python", tool),
            cwd=place,
            failure="새 버전에 필요한 PostgreSQL을 받지 못했습니다.",
        )
        return folder

    @contextlib.contextmanager
    def _pausing(self, server: dict[str, Any] | None) -> Iterator[None]:
        """서버를 멈추고, 다 바꿀 때까지 아무도 이 데이터로 켜지 못하게 한다."""
        if not self.layout.home.exists():
            yield
            return
        if server is not None:
            self.paused = server
            with contextlib.suppress(ProcessLookupError):
                os.kill(server["pid"], PAUSE)
        # 시험하는 새 버전은 이 번호를 보고, 켠 쪽이 폴더를 잠갔는지 안다.
        port = server["port"] if server is not None else 0
        record = {"pid": os.getpid(), "port": port, "program": str(PACKAGE)}
        limit_s = _PAUSE_LIMIT_S if server is not None else 1.0
        failure = "이 데이터를 쓰는 서버가 멈추지 않았습니다. `automaticdb status`로 확인하세요."
        with only_one(self.layout, record, limit_s=limit_s, failure=failure) as using:
            self.checkout.locks.append(using)
            try:
                yield
            finally:
                self.checkout.locks.remove(using)

    @contextlib.contextmanager
    def _alone(self) -> Iterator[None]:
        """프로그램의 파일을 쓰는 서버가 없게 한다."""
        deadline = time.monotonic() + 5
        while (using := hold(USE_LOCK, alone=True)) is None:
            if time.monotonic() > deadline:
                raise SetupError(
                    "이 프로그램으로 실행 중인 서버가 더 있습니다. 다른 데이터 폴더를 쓰는 서버를 "
                    "모두 종료하거나, 하나뿐이면 --home으로 그 폴더를 지정하세요."
                )
            time.sleep(0.1)
        self.checkout.locks.append(using)
        try:
            yield
        finally:
            self.checkout.locks.remove(using)
            os.close(using)

    def _replace(
        self,
        place: Path,
        binaries: Path,
        server: dict[str, Any] | None,
        fresh_postgres: Path | None,
    ) -> None:
        layout = self.layout
        if layout.kept.exists():
            # 앞선 업데이트가 갑자기 꺼졌다.
            self._restore(binaries)
        try:
            if (layout.data / "PG_VERSION").exists():
                stop_leftover(layout, binaries)
                if not dbsetup.is_applied(layout, place / "migrations"):
                    self._keep_copy(binaries)
                self._try_out(place, server["arguments"] if server is not None else ["start"])
            self.can_stop_at_once = False
            self.checkout.swap(self.old, self.new, fresh_postgres)
        except NotUndone:
            # 데이터도 그대로 둔다. 다음에 켤 때 프로그램을 먼저 되돌리고 데이터를 되돌린다.
            self.is_broken = True
            raise
        except BaseException:
            try:
                self._restore(binaries)
            except (SetupError, OSError) as error:
                self.is_broken = True
                _tell(str(error))
            raise
        self._drop_copy()

    # 데이터

    def _keep_copy(self, binaries: Path) -> None:
        """데이터 폴더를 복사해 둔다. 서버가 꺼져 있을 때만 부른다."""
        layout = self.layout
        copy = str(layout.unfinished_copy)
        failure = "데이터를 복사해 두지 못했습니다."

        def as_db(*command: str) -> None:
            answer = subprocess.run(
                command,
                env=child_environment(),
                cwd="/",
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                start_new_session=True,
                pass_fds=self.checkout.locks,
                check=False,
                **account_options(layout.db_account),
            )
            if answer.returncode != 0:
                raise SetupError(f"{failure}\n{answer.stderr.strip()[-2000:]}")

        with dbsetup.alone(layout):
            # 도는 데이터베이스의 폴더를 복사하면 쓸 수 없는 것이 될 수 있다.
            wait_until_off(layout.data)
            as_db("rm", "-rf", copy)
            try:
                # 파일 시스템이 할 수 있으면 공간을 더 쓰지 않고 바로 복사한다.
                options = ("-Rpc",) if sys.platform == "darwin" else ("-a", "--reflink=always")
                as_db("cp", *options, str(layout.data), copy)
            except SetupError:
                as_db("rm", "-rf", copy)
                self._check_room()
                _tell("데이터를 복사해 두고 있습니다. 데이터가 많으면 몇 분 걸릴 수 있습니다.")
                as_db("cp", "-Rp", str(layout.data), copy)
            # 갑자기 꺼져도 온전하게, 디스크에 다 적힌 것을 본 뒤에 이름을 바꾼다.
            as_db(str(binaries / "initdb"), "--sync-only", "-D", copy)
            layout.unfinished_copy.rename(layout.kept)
            sync_folder(layout.private)

    def _check_room(self) -> None:
        needed = _SPARE_BYTES + sum(
            os.lstat(os.path.join(folder, name)).st_size
            for folder, _, names in os.walk(self.layout.data)
            for name in names
        )
        free = shutil.disk_usage(self.layout.private).free
        if free < needed:
            raise SetupError(
                "업데이트하기 전에 데이터를 복사해 둘 공간이 부족합니다. "
                f"필요한 공간: {_gigabytes(needed)}, 남은 공간: {_gigabytes(free)}"
            )

    def _drop_copy(self) -> None:
        """새 버전으로 정해졌다. 서버가 데이터를 받기 전에 지워야, 다음에 켤 때 되돌리지 않는다."""
        layout = self.layout
        if not layout.kept.exists():
            return
        # 지우다 꺼져도 반쯤 지운 것을 진짜로 보지 않게 이름부터 바꾼다. 바꾸지 못했으면 다음에
        # 켤 때 되돌리고 마이그레이션을 다시 한다.
        with contextlib.suppress(OSError):
            layout.kept.rename(layout.dropped)
            sync_folder(layout.private)
        shutil.rmtree(layout.dropped, ignore_errors=True)

    def _restore(self, binaries: Path) -> None:
        """이전 버전으로 데이터 폴더를 맞춘다. 떼어 둔 복사본이 있으면 되돌린다."""
        self.can_stop_at_once = False
        # 시험이 갑자기 죽었으면 PostgreSQL만 남아 있을 수 있다.
        stop_leftover(self.layout, binaries)
        if (self.layout.data / "PG_VERSION").exists() or self.layout.kept.exists():
            ended = run_as(self.layout.db_account, dbsetup.command(self.layout, binaries))
            if ended != 0 and self.layout.kept.exists():
                raise SetupError(
                    "데이터를 되돌리지 못했습니다. 업데이트하기 전의 데이터는 "
                    f"{self.layout.kept}에 그대로 있습니다. 서버를 실행하면 다시 되돌립니다."
                )

    # 시험

    def _try_out(self, place: Path, arguments: list[str]) -> None:
        """새 버전을 데이터와 함께 켜 본다. 새 버전이 스스로 보고 끝난 값으로 알린다."""
        python = place / ".venv" / "bin" / "python"
        log = place.with_suffix(".log")
        # 이제부터는 신호를 받아도, 시험이 다 끝난 것을 보고 나서 되돌린다.
        self.can_stop_at_once = False
        # 오류 글에 데이터의 값이 섞일 수 있어 다른 계정이 읽지 못하게 한다.
        with open(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as output:
            process = subprocess.Popen(
                [python, "-m", "automaticdb", *arguments, "--home", self.layout.home, "--trial"],
                cwd="/",
                # 이쪽이 갑자기 죽으면 닫히고, 시험도 그만둔다.
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=output,
                start_new_session=True,
                pass_fds=self.checkout.locks,
            )
        is_told = False
        while (ended := process.poll()) is None:
            if self.is_asked_to_stop and not is_told:
                _tell("중단하고 있습니다.")
                process.terminate()
                is_told = True
            time.sleep(0.1)
        if self.is_asked_to_stop:
            raise KeyboardInterrupt
        if ended != 0:
            said = log.read_text(encoding="utf-8", errors="replace").strip()
            raise SetupError(f"새 버전이 이 PC에서 실행되지 않았습니다.\n{said[-4000:]}")


def _use_settings_of(server: dict[str, Any]) -> None:
    """서버를 켤 때의 설정으로 새 버전을 시험한다. 이 터미널의 설정은 다를 수 있다."""
    for name in [name for name in os.environ if name.startswith(SETTING_PREFIX) or name == "TZ"]:
        del os.environ[name]
    os.environ.update(server["environment"])


def _differs(one: Path, other: Path, name: str) -> bool:
    files = (one / name, other / name)
    return files[1].is_file() and files[0].read_bytes() != files[1].read_bytes()


def _gigabytes(size: int) -> str:
    return f"{size / 1024**3:.1f}GB"


_LOOK_AT_THE_SERVER = "서버를 실행한 터미널의 기록을 확인하고 `automaticdb start`로 실행하세요."


def _report(work: _Work, trouble: str | None) -> int:
    server = work.paused
    is_back = server is not None and _is_back(work.layout, server)
    if trouble is None:
        if server is None:
            _tell("업데이트했습니다. `automaticdb start`로 실행하세요.")
        elif is_back:
            _tell(f"업데이트했습니다. http://localhost:{server['port']} 에서 다시 실행 중입니다.")
        else:
            _tell("업데이트했지만 서버가 다시 시작되지 않았습니다. " + _LOOK_AT_THE_SERVER)
        if work.must_rebuild_llama:
            _tell(
                "AI 추천의 실행 파일을 만드는 방법이 바뀌었습니다. 다음 명령으로 다시 만든 뒤 "
                "서버를 종료하고 다시 실행하세요.\n"
                "uv run --with cmake --with ninja python tools/build_llama.py"
            )
        return 0 if server is None or is_back else 1
    with contextlib.suppress(OSError):
        print(trouble, file=sys.stderr, flush=True)
    if not work.is_broken and work.has_begun:
        _tell("프로그램과 데이터는 업데이트하기 전과 같습니다.")
    if is_back:
        _tell("서버는 이전 버전으로 다시 실행 중입니다.")
    elif server is not None:
        _tell("서버가 다시 시작되지 않았습니다. " + _LOOK_AT_THE_SERVER)
    return 1


def _is_back(layout: Layout, server: dict[str, Any]) -> bool:
    """멈춰 둔 서버가 다시 켜져 답하는가."""
    deadline = time.monotonic() + _BACK_LIMIT_S
    while time.monotonic() < deadline:
        if running(layout) is not None and ask_health(server["port"]) is not None:
            return True
        try:
            os.kill(server["pid"], 0)
        except ProcessLookupError:
            return False
        time.sleep(0.2)
    return False
