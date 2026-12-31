"""확장을 받아 확인하고 놓는 프로세스. 관리 프로세스가 켠다.

웹은 새 버전을 찾아보라고만 할 수 있다. 놓고, 되돌리고, 지우는 것은 집행이 패스키를 확인한 뒤에
다른 소켓으로 시킨다. 받은 코드는 여기에서 실행하지 않는다. DB에는 로그인하지 못한다.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from packaging.version import Version
from pydantic import BaseModel

from automaticdb.ask import Listener, on_stop
from automaticdb.extension import place, shop, versions
from automaticdb.extension.known import EXTENSIONS, Extension
from automaticdb.extension.manifest import DoesNotFit, Manifest, Misfit, read
from automaticdb.extension.wish import Done, Program, Wish, done_file, wish_file, write
from automaticdb.extension.wish import read as read_told
from automaticdb.process import say, stop_when_abandoned

_NO_ROOM = (errno.ENOSPC, errno.EDQUOT)

Step = Literal["looking", "fetching", "placing", "trying", "removing"]
Failure = Literal[
    "network",
    "no_release",
    "nothing_fits",
    "needs_update",
    "not_genuine",
    "no_space",
    "not_placed",
    "not_starting",
    "not_stopped",
    "data_left",
    "interrupted",
    "python_changed",
]

#: 놓기 전에 디스크에 이만큼은 비어 있어야 한다.
_ROOM = 2 * 1024**3
#: 상태를 적는 데 넉넉한 자리.
_ROOM_TO_WRITE = 1024**2
#: 켜는 쪽이 새것을 켜 보고 답할 때까지 기다리는 시간.
_TRY_LIMIT_S = 120.0
_FINISH_LIMIT_S = 10.0
#: 그만두라고 한 뒤 기다리는 시간. 닿지 않는 곳을 기다리느라 이보다 늦게 멈출 수 있다.
_CANCEL_LIMIT_S = 15.0


class _Failed(Exception):
    def __init__(self, why: Failure) -> None:
        super().__init__(why)
        self.why = why


class Installed(BaseModel):
    sha256: str
    released_at: str
    #: 환경을 만든 파이썬.
    python: str
    program: Program


class _Record(BaseModel):
    now: Installed | None = None
    #: 바로 앞에 쓰던 것. 되돌릴 수 있게 남겨 둔다.
    before: Installed | None = None
    #: 쓰는 버전을 만든 쪽이 거둬들였다.
    withdrawn: bool = False
    #: 놓거나 지우는 중이다. 켤 때 참이면 도중에 꺼진 것이다.
    busy: bool = False


@dataclass(frozen=True)
class _Offer:
    """확인을 마치고, 사람이 허락하기를 기다리는 버전."""

    release: shop.Release
    wheel: Path
    manifest: Manifest
    pins: list[str]


class Installer:
    """확장 하나를 맡는다."""

    def __init__(self, extension: Extension, folder: Path) -> None:
        self.extension = extension
        own = folder / "install"
        self._programs = folder / "programs" / extension.key
        #: 확인을 마친 파일. 인터넷 없이 환경을 다시 만들 때 쓴다.
        self._kept = own / "kept" / extension.key
        self._offered = own / "offer" / extension.key
        self._record_file = own / f"{extension.key}.json"
        self._wish_file = wish_file(folder, extension.key)
        self._done_file = done_file(folder, extension.key)
        self._record = read_told(self._record_file, _Record) or _Record()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        #: 이 프로세스가 끝나는 중이다.
        self._is_over = False
        self._thread: threading.Thread | None = None
        self._step: Step | None = None
        self._failure: Failure | None = None
        self._offer: _Offer | None = None
        #: 찾아보았는데 맞지 않아 건너뛴, 가장 새 버전과 그 까닭.
        self._skipped: tuple[Version, Misfit] | None = None
        #: 더 새것이 없다고 마지막으로 확인한 때.
        self._checked_at: str | None = None

    # --- 웹과 집행이 부르는 것 ---

    def status(self) -> dict[str, Any]:
        now, before, offer = self._record.now, self._record.before, self._offer
        return {
            "version": now and now.program.version,
            "released_at": now and now.released_at,
            "before": before and before.program.version,
            "withdrawn": self._record.withdrawn,
            "broken": now is not None and self._step is None and self._is_broken(now),
            "step": self._step,
            "failure": self._failure,
            "offer": offer
            and {
                "version": str(offer.release.version),
                "sha256": offer.release.sha256,
                "released_at": offer.release.released_at,
                "trial": offer.release.version.is_prerelease,
            },
            "skipped": self._skipped
            and {"version": str(self._skipped[0]), "why": self._skipped[1]},
            "checked_at": self._checked_at,
        }

    def look(self) -> bool:
        """맞는 버전을 찾아 받아서 확인한다. 놓지는 않는다."""
        return self._begin("looking", self._look)

    def cancel(self) -> None:
        """하던 일을 그만두고, 찾아 둔 것과 실패한 까닭도 치운다."""
        thread = None
        with self._lock:
            # 켜 보거나 지우는 일은 곧 끝난다. 반쯤 된 채로 그만두지 않는다.
            if self._step in ("looking", "fetching", "placing"):
                thread = self._thread
                self._stop.set()
        # 기다리는 동안 다른 물음과 집행의 주문에는 답한다.
        if thread is not None:
            thread.join(_CANCEL_LIMIT_S)
        with self._lock:
            if self._step is None:
                self._offer = self._failure = self._skipped = None

    # 아래 셋의 `until`은 이때까지 시작하지 못하면 하지 말라는 뜻이다(`time.monotonic`). 시킨 쪽이
    # 기다리다 거절한 일을 뒤늦게 하지 않는다.

    def install(self, version: str, sha256: str, until: float) -> bool:
        """사람이 허락한 것이 확인해 둔 바로 그 파일일 때만 놓는다."""
        offer = self._offer
        if offer is None or (str(offer.release.version), offer.release.sha256) != (version, sha256):
            return False
        return self._begin("fetching", lambda: self._install(offer), changes=True, until=until)

    def go_back(self, version: str, until: float) -> bool:
        before = self._record.before
        if before is None or before.program.version != version:
            return False
        return self._begin("placing", lambda: self._go_back(before), changes=True, until=until)

    def remove(self, until: float, *, forget: bool) -> bool:
        if self._record.now is None:
            return False
        return self._begin("removing", lambda: self._remove(forget), changes=True, until=until)

    def settle(self) -> None:
        """켤 때 한 번 부른다. 도중에 꺼진 것을 치우고, 환경이 깨졌으면 다시 만든다."""
        if self._record.busy:
            self._failure = "interrupted"
            self._mark(busy=False)
        now = self._record.now
        if self._wished() != _program_of(now):
            with contextlib.suppress(OSError):
                self._ask_to_run(_program_of(now))
        self._sweep()
        if now is not None and self._is_broken(now):
            self._begin("placing", lambda: self._rebuild(now), changes=True)

    def finish(self) -> None:
        """하던 일을 놓고 끝낸다. 놓던 중이었으면 다음에 켤 때 그렇게 알린다."""
        self._is_over = True
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(_FINISH_LIMIT_S)

    # --- 한 번에 하나씩 하는 일 ---

    def _begin(
        self,
        step: Step,
        work: Callable[[], None],
        *,
        changes: bool = False,
        until: float | None = None,
    ) -> bool:
        with self._lock:
            if self._step is not None or self._is_over:
                return False
            if changes:
                self._mark(busy=True)
            if until is not None and time.monotonic() > until:
                self._mark(busy=False)
                return False
            self._step, self._failure = step, None
            self._stop.clear()
            self._thread = threading.Thread(target=self._work, args=(work, changes), daemon=True)
            self._thread.start()
            return True

    def _work(self, work: Callable[[], None], changes: bool) -> None:
        failure: Failure | None = None
        try:
            work()
        except shop.Stopped:
            pass
        except _Failed as error:
            failure = error.why
        except shop.NotReached as error:
            say(f"{self.extension.name}을(를) 받지 못했습니다. {error}")
            failure = "network"
        except place.NotPlaced:
            failure = "not_placed"
        except Exception as error:
            is_full = isinstance(error, OSError) and error.errno in _NO_ROOM
            failure = "no_space" if is_full else "not_placed"
            say(f"{self.extension.name}을(를) 다루지 못했습니다: {type(error).__qualname__}")
        if self._is_over:
            return
        if changes:
            with contextlib.suppress(OSError):
                self._sweep()
            self._mark(busy=False)
        # 그만두라고 한 뒤에 틀린 것은 알릴 일이 아니다.
        self._failure = None if self._stop.is_set() else failure
        self._step = None

    def _look(self) -> None:
        from automaticdb.extension import proof

        self._offer = self._skipped = self._checked_at = None
        _empty(self._offered)
        releases = shop.list_releases(self.extension.package, self._stop)
        now = self._record.now
        installed = Version(now.program.version) if now is not None else None
        if now is not None:
            self._save(
                withdrawn=any(one.withdrawn and one.version == installed for one in releases)
            )
        misfit: Misfit | None = None
        is_broken = now is not None and self._is_broken(now)
        for release in versions.in_order(releases, installed, again=is_broken):
            wheel = shop.fetch(release, self._offered, self._stop)
            try:
                proof.check(
                    wheel,
                    shop.read_proof(self.extension.package, release, self._stop),
                    self.extension,
                )
                manifest, pins = read(wheel, self.extension)
            except (shop.NotThere, proof.NotGenuine) as error:
                # 아래 버전으로 넘어가지 않는다. 가장 새것이 가짜라면 알려야 한다.
                say(f"{release.file}의 출처를 확인하지 못했습니다: {error}")
                raise _Failed("not_genuine") from error
            except proof.Unreachable as error:
                raise shop.NotReached(str(error)) from error
            except DoesNotFit as error:
                if misfit is None:
                    misfit = error.why
                    self._skipped = release.version, misfit
                continue
            self._offer = _Offer(release, wheel, manifest, pins)
            return
        if installed is None:
            if misfit is None:
                raise _Failed("no_release")
            raise _Failed("needs_update" if misfit == "too_new" else "nothing_fits")
        # 쓰는 것이 있으면 틀린 것이 아니다. 더 새것이 맞지 않는다고만 알린다.
        if misfit is None:
            self._checked_at = datetime.now(UTC).isoformat()

    def _install(self, offer: _Offer) -> None:
        self._check_room()
        version = str(offer.release.version)
        kept = self._kept / version
        _empty(kept)
        wheel = offer.wheel.rename(kept / offer.wheel.name)
        self._offer = None
        # 허락받은 해시와 견준 뒤로 이쪽만 쓰는 폴더에 있었다. 그래도 놓기 직전에 다시 본다.
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != offer.release.sha256:
            raise _Failed("not_genuine")
        libraries, everything = _lists(kept)
        libraries.write_text("".join(f"{pin}\n" for pin in offer.pins), encoding="utf-8")
        own = f"{self.extension.package}=={version} --hash=sha256:{offer.release.sha256}"
        everything.write_text("".join(f"{pin}\n" for pin in [*offer.pins, own]), encoding="utf-8")
        program = Program(
            version=version,
            folder=self._free_name(version),
            check=offer.manifest.commands.version,
            screen=offer.manifest.commands.screen,
        )
        self._programs.mkdir(exist_ok=True)
        self._programs.chmod(0o755)
        environment = self._programs / program.folder
        place.make(environment, self._stop)
        place.fetch(environment, libraries, kept, self._stop)
        self._step = "placing"
        place.fill(environment, everything, kept, self._stop)
        self._switch(
            Installed(
                sha256=offer.release.sha256,
                released_at=offer.release.released_at,
                python=place.this_python(),
                program=program,
            ),
            # 깨진 것을 같은 버전으로 다시 놓았으면, 앞에 쓰던 것도 그대로다.
            before=self._record.before if self._is_now(version) else self._record.now,
        )

    def _rebuild(self, now: Installed) -> None:
        withdrawn = self._record.withdrawn
        self._switch(self._rebuilt(now), before=self._record.before)
        self._save(withdrawn=withdrawn)

    def _go_back(self, before: Installed) -> None:
        # 되돌린 까닭이 있을 테니, 버린 쪽으로 다시 돌아가는 길은 두지 않는다.
        self._switch(self._rebuilt(before) if self._is_broken(before) else before, before=None)

    def _remove(self, forget: bool) -> None:
        # 디스크가 차서 지우는 일이 많다. 적을 자리가 없으면 받아 둔 것부터 지운다.
        if shutil.disk_usage(self._record_file.parent).free < _ROOM_TO_WRITE:
            shutil.rmtree(self._kept, ignore_errors=True)
        done = self._wait_for(self._ask_to_run(None, forget=forget))
        self._offer = self._checked_at = self._skipped = None
        # 놓은 프로그램은 이쪽 것이다. 확장의 계정이 답하지 않거나 못 했다고 해도 지운다.
        self._save(now=None, before=None, withdrawn=False, busy=False)
        if done is None or not (done.ok or forget):
            raise _Failed("not_stopped")
        if not done.ok:
            raise _Failed("data_left")

    def _rebuilt(self, one: Installed) -> Installed:
        """받아 둔 파일로 지금의 파이썬에 맞는 환경을 다시 만든다."""
        kept = self._kept / one.program.version
        program = one.program.model_copy(update={"folder": self._free_name(one.program.version)})
        environment = self._programs / program.folder
        try:
            place.make(environment, self._stop)
            place.fill(environment, _lists(kept)[1], kept, self._stop)
        except (place.NotPlaced, OSError) as error:
            raise _Failed("python_changed") from error
        return one.model_copy(update={"program": program, "python": place.this_python()})

    def _switch(self, new: Installed, *, before: Installed | None) -> None:
        """켜는 쪽이 새것을 켜 보고 되면 바꾼다. 안 되면 쓰던 것을 그대로 쓴다."""
        with self._lock:
            # 여기까지는 그만둘 수 있고, 여기부터는 끝까지 한다.
            if self._stop.is_set():
                raise shop.Stopped
            self._step = "trying"
        done = self._wait_for(self._ask_to_run(new.program))
        if done is None or not done.ok:
            self._ask_to_run(_program_of(self._record.now))
            raise _Failed("not_starting")
        try:
            self._save(now=new, before=before, withdrawn=False, busy=False)
        except OSError:
            # 적지 못한 것을 켜 두면 다시 켰을 때 어긋난다.
            self._wait_for(self._ask_to_run(_program_of(self._record.now)))
            raise

    # --- 켜는 쪽과 디스크 ---

    def _ask_to_run(self, program: Program | None, *, forget: bool = False) -> int:
        serial = self._next_serial()
        write(self._wish_file, Wish(serial=serial, program=program, forget=forget))
        return serial

    def _wished(self) -> Program | None:
        """켜 달라고 마지막으로 적은 것."""
        wish = read_told(self._wish_file, Wish)
        return wish.program if wish is not None else None

    def _next_serial(self) -> int:
        wish = read_told(self._wish_file, Wish)
        return (wish.serial if wish is not None else 0) + 1

    def _wait_for(self, serial: int) -> Done | None:
        """켜는 쪽의 답. 제때 답하지 않으면 None."""
        deadline = time.monotonic() + _TRY_LIMIT_S
        while time.monotonic() < deadline:
            if self._is_over:
                raise shop.Stopped
            done = read_told(self._done_file, Done)
            if done is not None and done.serial == serial:
                return done
            time.sleep(0.1)
        return None

    def _free_name(self, version: str) -> str:
        """아직 쓰지 않은 폴더의 이름. 만든 환경은 옮길 수 없어 처음부터 제자리에 만든다."""
        name = f"{version}-{self._next_serial()}"
        shutil.rmtree(self._programs / name, ignore_errors=True)
        return name

    def _is_now(self, version: str) -> bool:
        now = self._record.now
        return now is not None and now.program.version == version

    def _is_broken(self, one: Installed) -> bool:
        python = self._programs / one.program.folder / "bin" / "python"
        return one.python != place.this_python() or not python.exists()

    def _check_room(self) -> None:
        for folder in (self._programs.parent, self._kept.parents[1]):
            if shutil.disk_usage(folder).free < _ROOM:
                raise _Failed("no_space")

    def _sweep(self) -> None:
        """쓰지 않는 것을 지운다. 켜 달라고 적어 둔 것은 아직 돌고 있을 수 있어 남긴다."""
        kept = (*map(_program_of, (self._record.now, self._record.before)), self._wished())
        used = [one for one in kept if one is not None]
        for folder, names in (
            (self._programs, {one.folder for one in used}),
            (self._kept, {one.version for one in used}),
        ):
            for old in folder.iterdir() if folder.exists() else ():
                if old.name not in names:
                    shutil.rmtree(old, ignore_errors=True)

    def _save(self, **changed: Any) -> None:
        fresh = self._record.model_copy(update=changed)
        write(self._record_file, fresh, 0o600)
        self._record = fresh

    def _mark(self, *, busy: bool) -> None:
        """도중에 꺼졌는지 알아볼 표시. 디스크가 차서 적지 못해도 하던 일은 한다."""
        if self._record.busy == busy:
            return
        try:
            self._save(busy=busy)
        except OSError as error:
            say(f"{self.extension.name}의 상태를 적지 못했습니다: {error}")


def _program_of(one: Installed | None) -> Program | None:
    return one.program if one is not None else None


def _empty(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)


def _lists(kept: Path) -> tuple[Path, Path]:
    """딸린 라이브러리의 목록과, 프로그램까지 더한 목록."""
    return kept / "libraries.txt", kept / "all.txt"


def _hear(installers: dict[str, Installer], asked: dict[str, Any]) -> dict[str, Any]:
    """웹이 묻는 것."""
    one = installers[asked["extension"]]
    match asked["do"]:
        case "look":
            one.look()
        case "cancel":
            one.cancel()
    return one.status()


def _obey(installers: dict[str, Installer], asked: dict[str, Any]) -> dict[str, Any]:
    """집행이 시키는 것."""
    one = installers[asked["extension"]]
    match asked["do"]:
        case "install":
            taken = one.install(asked["version"], asked["sha256"], asked["until"])
        case "go_back":
            taken = one.go_back(asked["version"], asked["until"])
        case "remove":
            taken = one.remove(asked["until"], forget=asked["forget"])
        case _:
            taken = False
    return {"taken": taken}


def main() -> None:
    os.umask(0o077)
    # 조회와 저장이 먼저다.
    os.nice(10)
    folder = Path(sys.argv[1])
    Path(os.environ["HOME"]).mkdir(exist_ok=True)
    # 지난번에 갑자기 꺼지면서 남은 것.
    shutil.rmtree(place.temporary_folder(), ignore_errors=True)
    installers = {key: Installer(one, folder) for key, one in EXTENSIONS.items()}
    # 업데이트가 새 버전을 시험하느라 켠 것이면 아무것도 바꾸지 않는다.
    if sys.argv[2:] != ["trial"]:
        for one in installers.values():
            one.settle()
    ask = Listener(folder / "install" / "ask.sock", lambda asked: _hear(installers, asked))
    order = Listener(folder / "order" / "order.sock", lambda asked: _obey(installers, asked))
    on_stop(ask.shutdown)
    stop_when_abandoned()
    threading.Thread(target=order.serve_forever, daemon=True).start()
    ask.serve_forever()
    for one in installers.values():
        one.finish()


if __name__ == "__main__":
    main()
