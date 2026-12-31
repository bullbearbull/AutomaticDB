"""놓아 둔 확장을 켜고 돌보는 프로세스. 관리 프로세스가 그 확장의 계정으로 켠다.

확장은 이 프로세스의 자식으로 같은 계정에서 돈다. 전용 계정으로 돌 때는 AutomaticDB의 데이터와
열쇠를 읽지 못하고, 놓인 프로그램을 고치지도 못한다. 확장이 죽어도 AutomaticDB는 그대로 돈다.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal

from packaging.version import InvalidVersion, Version

from automaticdb.ask import Listener, on_stop
from automaticdb.extension.family import adopt, clear_dead, descendants, end_descendants
from automaticdb.extension.known import EXTENSIONS, Extension
from automaticdb.extension.wish import Done, Program, Wish, done_file, read, wish_file, write
from automaticdb.postgres import child_environment
from automaticdb.process import say, stop_when_abandoned

#: `none`은 켤 것이 없다. `failed`는 켜지지 않거나, 켜자마자 죽기를 되풀이해 그만두었다.
State = Literal["none", "starting", "running", "stopped", "failed"]

_LOOK_EVERY_S = 0.2
_CHECK_LIMIT_S = 60.0
_STOP_LIMIT_S = 10.0
#: 이만큼 살아 있었으면, 다음에 죽어도 잇따라 죽은 것으로 세지 않는다.
_STEADY_S = 60.0
_MOST_DEATHS = 5
_LONGEST_LOG = 5 * 1024 * 1024
_SANDBOX = Path("/usr/bin/sandbox-exec")


class Runner:
    def __init__(self, extension: Extension, folder: Path) -> None:
        self.extension = extension
        #: 이 PC의 AutomaticDB가 쓰는 폴더 전체.
        self._home = folder.parent
        self._programs = folder / "programs" / extension.key
        self._own = folder / extension.key
        #: 확장이 저장하는 곳. 확장에게는 이곳이 홈 폴더다.
        self._data = self._own / "data"
        self._log = self._own / "log"
        self._port_file = self._own / "port"
        #: 사람이 멈춰 두었다. 다시 켜도 그대로다.
        self._stopped_file = self._own / "stopped"
        self._wish_file = wish_file(folder, extension.key)
        self._done_file = done_file(folder, extension.key)
        # 켜지지 않은 것은 이쪽이 다시 켜졌을 때 한 번 더 해 본다. 그때만 바빴을 수 있다.
        told = read(self._done_file, Done)
        self._told = told if told is not None and told.ok else None
        self._wish: Wish | None = None
        self._program: Program | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._port = 0
        self._token = ""
        self._started_at = 0.0
        self._answers = False
        self._deaths = 0
        self._retry_at = 0.0
        self._again = False
        self._over = threading.Event()

    # --- 웹이 부르는 것 ---

    def answer(self, asked: dict[str, Any]) -> dict[str, Any]:
        match asked["do"]:
            case "stop":
                self._stopped_file.touch(mode=0o600)
                self._wait_until("stopped", "failed", "none")
            case "start":
                self._stopped_file.unlink(missing_ok=True)
                self._again = True
                self._wait_until("starting", "running", "none")
            case "open" if self.state == "running":
                return {"port": self._port, "token": self._token}
        return {"state": self.state, "version": self._program and self._program.version}

    @property
    def state(self) -> State:
        if self._program is None:
            if self._wish is None or self._wish.program is None:
                return "none"
            is_refused = self._told is not None and not self._told.ok
            return "failed" if is_refused and not self._again else "starting"
        if self._process is not None:
            return "running" if self._answers else "starting"
        if self._stopped_file.exists():
            return "stopped"
        return "failed" if self._deaths >= _MOST_DEATHS and not self._again else "starting"

    def _wait_until(self, *states: State) -> None:
        deadline = time.monotonic() + _STOP_LIMIT_S + 5
        while self.state not in states and time.monotonic() < deadline:
            time.sleep(0.05)

    # --- 돌보기 ---

    def look_after(self) -> None:
        """`finish`를 부를 때까지 돈다. 켜고 끄는 것은 모두 이 스레드가 한다."""
        try:
            while not self._over.wait(_LOOK_EVERY_S):
                self._wish = read(self._wish_file, Wish)
                if self._wish is not None:
                    self._follow(self._wish)
                self._look()
                clear_dead(self._process.pid if self._process is not None else None)
        finally:
            self._halt()

    def idle(self) -> None:
        self._over.wait()

    def finish(self) -> None:
        self._over.set()

    def _follow(self, wish: Wish) -> None:
        """놓는 쪽이 새로 적었으면 그대로 하고, 했는지 알린다."""
        if self._told is not None and self._told.serial == wish.serial:
            if self._program is None and self._told.ok:
                # 앞서 켜 본 것이다. 이쪽만 다시 켜졌다.
                self._program = wish.program
            if self._program is not None or self._told.ok or not self._again:
                return
        ok = True
        if wish.program is None:
            ok = self._halt()
            self._program = None
            self._stopped_file.unlink(missing_ok=True)
            if wish.forget:
                # 기록에도 다루던 자료의 이름이 남았을 수 있다.
                self._log.unlink(missing_ok=True)
                self._port_file.unlink(missing_ok=True)
                ok = _erase(self._data) and ok
        elif wish.program != self._program:
            ok = self._works(wish.program)
            if self._over.is_set():
                # 끄는 중이라 끝까지 보지 못했다. 다음에 다시 켜 본다.
                return
            if ok:
                self._halt()
                self._program = wish.program
                self._deaths, self._retry_at = 0, 0.0
        self._told = Done(serial=wish.serial, ok=ok)
        write(self._done_file, self._told)

    def _works(self, program: Program) -> bool:
        """받은 코드를 처음으로 돌려 본다. 놓은 버전을 말하면 쓸 수 있는 것이다."""
        trouble = self._try(program)
        if trouble is not None and not self._over.is_set():
            say(f"{self.extension.name} {program.version}이(가) 실행되지 않습니다. {trouble}")
        return trouble is None

    def _try(self, program: Program) -> str | None:
        """안 되면 그 까닭."""
        try:
            process = subprocess.Popen(
                self._command(program, program.check),
                env=self._environment(),
                cwd=self._data,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                process_group=0,
            )
        except OSError as error:
            return str(error)
        deadline = time.monotonic() + _CHECK_LIMIT_S
        try:
            while True:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    said, trouble = process.communicate(timeout=_LOOK_EVERY_S)
                    break
                if self._over.is_set() or time.monotonic() > deadline:
                    return "제때 답하지 않았습니다."
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        if process.returncode != 0:
            return f"끝난 값 {process.returncode}: {trouble.strip()[-2000:]}"
        with contextlib.suppress(InvalidVersion):
            if Version((said.split() or [""])[-1]) == Version(program.version):
                return None
        return f"다른 버전이라고 답했습니다: {said.strip()[-200:]}"

    def _look(self) -> None:
        if self._process is None:
            is_wanted = self._program is not None and not self._stopped_file.exists()
            if self._again:
                self._again, self._deaths, self._retry_at = False, 0, 0.0
            if is_wanted and self._deaths < _MOST_DEATHS and time.monotonic() >= self._retry_at:
                self._start()
            return
        if self._stopped_file.exists():
            self._halt()
            return
        code = self._process.poll()
        if code is not None:
            self._bury(code)
            return
        self._again = False
        if not self._answers:
            self._answers = _is_open(self._port)
        if self._log.stat().st_size > _LONGEST_LOG:
            os.truncate(self._log, 0)

    def _start(self) -> None:
        assert self._program is not None
        self._port = self._pick_port()
        # 켤 때마다 새로 만든다. 웹에만 알려 준다.
        self._token = secrets.token_urlsafe(32)
        self._answers = False
        words = [str(self._port) if one == "{port}" else one for one in self._program.screen]
        # 끄지 못하고 남은 임시 파일에 사람이 올린 자료가 있을 수 있다.
        shutil.rmtree(self._data / "tmp", ignore_errors=True)
        self._started_at = time.monotonic()
        with self._log.open("ab") as log:
            os.truncate(self._log, 0)
            try:
                self._process = subprocess.Popen(
                    self._command(self._program, words),
                    env=self._environment(**{self.extension.token: self._token}),
                    cwd=self._data,
                    stdin=subprocess.DEVNULL,
                    # 화면을 여는 주소와 토큰을 여기에 적는 확장이 있다.
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                )
            except OSError:
                self._bury(None)

    def _bury(self, code: int | None) -> None:
        """죽은 것을 세고, 점점 뜸하게 다시 켠다."""
        self._process = None
        self._clear({})
        if time.monotonic() - self._started_at >= _STEADY_S:
            self._deaths = 0
        self._deaths += 1
        wait_s = 2.0 ** (self._deaths - 1)
        self._retry_at = time.monotonic() + wait_s
        then = f"{wait_s:.0f}초 뒤에 다시 켭니다."
        if self._deaths >= _MOST_DEATHS:
            then = f"더 켜지 않습니다. 기록: {self._log}"
        say(f"{self.extension.name}이(가) 멈췄습니다(끝난 값 {code}). {then}")

    def _halt(self) -> bool:
        """끄고, 남은 것이 없는지 알려 준다."""
        # macOS에서는 어미가 끝나면 따로 떨어져 나간 자손을 찾을 수 없다. 끝내기 전에 알아 둔다.
        known: dict[int, str] = {}
        if self._process is not None:
            known = descendants(self._process.pid)
            self._process.terminate()
            try:
                self._process.wait(_STOP_LIMIT_S)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
            self._process = None
        return self._clear(known)

    def _clear(self, known: dict[int, str]) -> bool:
        """확장이 따로 켠 것까지 끝낸다."""
        own = os.getpid()
        return end_descendants(own, with_group=os.getpgrp() == own, also=known)

    def _command(self, program: Program, words: list[str]) -> list[str]:
        place = self._programs / program.folder / "bin"
        # 정해 둔 이름의 명령만 켠다. `-I`는 폴더와 환경 변수에서 다른 코드를 불러오지 않게 한다.
        command = [str(place / "python"), "-I", str(place / self.extension.program), *words]
        return fenced(command, closed=self._home, own=self._data, program=self._programs)

    def _environment(self, **extra: str) -> dict[str, str]:
        temporary = self._data / "tmp"
        temporary.mkdir(parents=True, exist_ok=True)
        return child_environment(HOME=str(self._data), TMPDIR=str(temporary), **extra)

    def _pick_port(self) -> int:
        """지난번의 포트를 이어 쓴다. 브라우저가 주소마다 따로 저장하는 화면 설정이 남는다."""
        try:
            port = int(self._port_file.read_text())
            if 1024 <= port <= 65535 and not _is_open(port):
                with socket.create_server(("127.0.0.1", port)):
                    return port
        except (OSError, ValueError):
            pass
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port = int(probe.getsockname()[1])
        self._port_file.write_text(str(port))
        return port


def fenced(command: list[str], *, closed: Path, own: Path, program: Path) -> list[str]:
    """macOS에서 `closed` 폴더를 열지 못하게 막아서 켜는 명령. 다른 곳에서는 그대로다.

    macOS에서는 AutomaticDB와 같은 계정으로 돌아 계정으로는 막을 수 없다. 저장된 데이터와
    열쇠만이라도 열거나 지우지 못하게 한다. 같은 계정의 다른 파일까지 지켜 주지는 않는다.
    """
    if sys.platform != "darwin" or not _SANDBOX.exists():
        return command
    rules = """
        (version 1)
        (allow default)
        (deny file* network-outbound (subpath (param "CLOSED")))
        (allow file-read-metadata (subpath (param "CLOSED")))
        (allow file-read* file-map-executable (subpath (param "PROGRAM")))
        (allow file* network-outbound (subpath (param "OWN")))
    """
    places = {"CLOSED": closed, "PROGRAM": program, "OWN": own}
    named = [word for name, place in places.items() for word in ("-D", f"{name}={place}")]
    return [str(_SANDBOX), *named, "-p", rules, *command]


def _erase(folder: Path) -> bool:
    """폴더를 통째로 지운다. 쓰지 못하게 해 둔 폴더가 안에 있어도 지운다."""
    left = [] if folder.is_symlink() else [folder]
    while left:
        one = left.pop()
        with contextlib.suppress(OSError):
            one.chmod(0o700)
            left += [Path(item) for item in os.scandir(one) if item.is_dir(follow_symlinks=False)]
    shutil.rmtree(folder, ignore_errors=True)
    return not os.path.lexists(folder)


def _is_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def main() -> None:
    os.umask(0o077)
    os.nice(5)
    adopt()
    key, folder, *words = sys.argv[1:]
    runner = Runner(EXTENSIONS[key], Path(folder))
    ask = Listener(Path(folder) / key / "ask.sock", runner.answer)
    on_stop(runner.finish)
    stop_when_abandoned()
    threading.Thread(target=ask.serve_forever, daemon=True).start()
    if words == ["trial"]:
        # 업데이트가 새 버전을 시험하느라 켠 것이면 확장은 켜지 않는다.
        runner.idle()
    else:
        runner.look_after()


if __name__ == "__main__":
    main()
