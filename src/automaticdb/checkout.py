"""GitHub에서 받은 폴더의 프로그램을 새 버전으로 바꾸고, 안 되면 되돌린다.

바꾸기 전에 어디로 되돌릴지를 적어 두고 다 바꾸면 지운다. 적어 둔 것이 남아 있으면 바꾸다가
꺼진 것이므로 다음에 켤 때 되돌린다. 그때는 파이썬 환경이 깨져 있을 수 있으므로 표준 라이브러리만
쓴다.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from automaticdb.errors import SetupError
from automaticdb.program import OWN, PACKAGE, PLAN, UPDATE_LOCK, find_checkout, hold

#: 새 버전을 풀어 시험하는 자리. 옮길 때 같은 디스크다.
STAGING = OWN / "new"
#: macOS에서 내려받아 쓰는 PostgreSQL.
BUNDLE = PACKAGE / "_postgres"
_OLD_BUNDLE = STAGING / "old_postgres"

_GIT_OPTIONS = (
    # 이 폴더에 걸어 둔 훅은 돌리지 않는다.
    "core.hooksPath=/dev/null",
    # 한글 파일 이름을 그대로 보여 준다.
    "core.quotePath=false",
    # 뒤에 남아 도는 것이 잠금을 쥐고 있지 않게 한다.
    "gc.auto=0",
    "maintenance.auto=false",
    "core.fsmonitor=false",
)
_MOST_LINES = 10


class NotUndone(SetupError):
    """새 버전으로 바꾸지도, 이전 버전으로 되돌리지도 못했다."""


@dataclass
class Checkout:
    root: Path
    uv: str
    #: 쥐고 있는 잠금. 켜는 명령에 물려주어, 이쪽만 죽어도 명령이 끝날 때까지 풀리지 않게 한다.
    locks: list[int] = field(default_factory=list)

    def run(self, *command: str | Path, cwd: Path, failure: str, **environment: str) -> str:
        answer = subprocess.run(
            [str(word) for word in command],
            cwd=cwd,
            env={**_plain_environment(), **environment},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            start_new_session=True,
            pass_fds=self.locks,
            check=False,
        )
        if answer.returncode != 0:
            raise SetupError(f"{failure}\n{answer.stderr.strip()[-2000:]}".strip())
        return answer.stdout

    def git(self, *words: str, failure: str = "깃 명령이 실패했습니다.") -> str:
        options = (word for option in _GIT_OPTIONS for word in ("-c", option))
        return self.run("git", *options, *words, cwd=self.root, failure=failure)

    def install(self, folder: Path, environment: Path) -> None:
        """이 폴더의 버전에 필요한 것을 그 환경에 설치한다. 다른 것이 깔려 있으면 그대로 둔다."""
        self.run(
            *(self.uv, "sync", "--frozen", "--no-dev", "--inexact"),
            cwd=folder,
            failure="필요한 패키지를 설치하지 못했습니다.",
            UV_PROJECT_ENVIRONMENT=str(environment),
        )

    def check_clean(self, old: str, new: str) -> None:
        """새 버전이 덮어쓸 것이 있으면 멈춘다."""
        changed = self.git("status", "--porcelain", "--untracked-files=no").splitlines()
        if changed:
            raise SetupError(
                f"이 폴더에 수정한 파일이 있어 업데이트하지 않았습니다: {self.root}\n"
                + "\n".join(shorten([line[3:] for line in changed]))
                + "\n`git diff`로 내용을 확인하고, 버려도 되면 `git restore 파일`로 되돌린 뒤 "
                "다시 실행하세요."
            )
        mine = self._find_untracked(old, new)
        if mine:
            raise SetupError(
                "새 버전에 있는 파일과 이름이 같은 파일이 있어 업데이트하지 않았습니다: "
                f"{self.root}\n" + "\n".join(shorten(mine)) + "\n"
                "다른 곳으로 옮긴 뒤 다시 실행하세요."
            )

    def _find_untracked(self, old: str, new: str) -> list[str]:
        """새 버전에서 더하는 이름인데 깃이 모르는 파일. 무시하는 파일도 찾는다."""
        added = self.git("diff", "-z", "--name-only", "--no-renames", "--diff-filter=A", old, new)
        there = self.git("ls-files", "-z", "--others")
        return sorted((set(added.split("\0")) & set(there.split("\0"))) - {""})

    def swap(self, old: str, new: str, fresh_bundle: Path | None) -> None:
        """폴더의 프로그램을 새 버전으로 바꾼다. 하나라도 안 되면 모두 되돌린다."""
        # 받는 동안에 고쳤을 수 있다.
        self.check_clean(old, new)
        environment = Path(sys.prefix)
        _write_plan({"old": old, "new": new, "uv": self.uv, "environment": str(environment)})
        try:
            if fresh_bundle is not None:
                BUNDLE.rename(_OLD_BUNDLE)
                fresh_bundle.rename(BUNDLE)
            self.git(
                *("merge", "--quiet", "--ff-only", "--no-overwrite-ignore", new),
                failure="받은 파일로 바꾸지 못했습니다.",
            )
            self.install(self.root, environment)
            self.run(
                *(sys.executable, "-m", "automaticdb", "--version"),
                cwd=self.root,
                failure="바꾼 프로그램이 실행되지 않습니다.",
            )
            _forget_plan()
        except (SetupError, OSError) as error:
            try:
                self.undo(old, new, environment)
            except (SetupError, OSError) as again:
                raise NotUndone(
                    f"{error}\n이전 버전으로 되돌리지 못했습니다: {again}\n"
                    "`automaticdb start`를 실행하면 다시 되돌립니다."
                ) from again
            raise

    def undo(self, old: str, new: str, environment: Path) -> None:
        """이전 버전으로 되돌린다. 어디까지 바꿨든, 몇 번을 하든 결과가 같다."""
        self._save_strangers(old, new)
        self.git("reset", "--quiet", "--hard", old)
        # 바꾸기 전에는 이런 파일이 없었다.
        for name in self._find_untracked(old, new):
            (self.root / name).unlink()
        if _OLD_BUNDLE.exists():
            if BUNDLE.is_symlink():
                BUNDLE.unlink()
            elif BUNDLE.exists():
                shutil.rmtree(BUNDLE)
            _OLD_BUNDLE.rename(BUNDLE)
        self.install(self.root, environment)
        _forget_plan()

    def _save_strangers(self, old: str, new: str) -> None:
        """이전 버전도 새 버전도 아닌 파일은 사람이 고친 것일 수 있다. 따로 남긴다."""
        differs = [
            set(self.git("diff", "-z", "--name-only", "--no-renames", one).split("\0"))
            for one in (old, new)
        ]
        folder = OWN / f"saved-{time.strftime('%Y%m%d-%H%M%S')}"
        for name in sorted(differs[0] & differs[1] - {""}):
            if (self.root / name).is_file():
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.root / name, folder / name)
        if folder.exists():
            print(f"고친 내용이 있는 파일을 따로 남겼습니다: {folder}", file=sys.stderr)


def undo_unfinished() -> bool:
    """업데이트가 프로그램을 바꾸다가 꺼졌으면 이전 버전으로 되돌린다.

    폴더의 프로그램이 바뀌어 지금의 프로세스를 다시 켜야 하면 참.
    """
    root = find_checkout()
    if root is None or not PLAN.exists():
        return False
    while (lock := hold(UPDATE_LOCK, alone=True)) is None:
        # 꺼진 것이 아니라 아직 바꾸고 있다.
        time.sleep(0.2)
    try:
        plan = _read_plan()
        if plan is None:
            return True
        print("끝나지 않은 업데이트가 있어 이전 버전으로 되돌리고 있습니다.", file=sys.stderr)
        # 그때 죽은 깃이 남긴 것이다.
        (root / ".git" / "index.lock").unlink(missing_ok=True)
        uv = plan["uv"] if Path(plan["uv"]).is_file() else find_uv()
        Checkout(root, uv, [lock]).undo(plan["old"], plan["new"], Path(plan["environment"]))
        shutil.rmtree(STAGING, ignore_errors=True)
    finally:
        os.close(lock)
    return True


def _write_plan(plan: dict[str, str]) -> None:
    # 바꾸다 꺼지면 이전 버전이 읽을 수도, 새 버전이 읽을 수도 있다. 적는 이름을 바꾸지 않는다.
    unfinished = PLAN.with_suffix(".new")
    with unfinished.open("w", encoding="utf-8") as file:
        json.dump(plan, file)
        file.flush()
        os.fsync(file.fileno())
    unfinished.rename(PLAN)
    _sync_folder(OWN)


def _read_plan() -> dict[str, str] | None:
    try:
        plan: dict[str, str] = json.loads(PLAN.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return plan


def _forget_plan() -> None:
    # 바꾼 파일이 모두 디스크에 적힌 뒤에 지운다. 깃과 uv는 적히기를 기다리지 않는다.
    os.sync()
    PLAN.unlink(missing_ok=True)
    _sync_folder(OWN)


def _sync_folder(folder: Path) -> None:
    place = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(place)
    finally:
        os.close(place)


def _plain_environment() -> dict[str, str]:
    """깃과 uv에 줄 환경 변수. 다른 폴더를 가리키는 것과, 답을 기다리게 하는 것을 뺀다."""
    away = {"VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
    kept = {name: value for name, value in os.environ.items() if name not in away}
    return {**kept, "GIT_TERMINAL_PROMPT": "0"}


def find_uv() -> str:
    # `uv run`으로 켰으면 그 uv의 자리가 `UV`에 적혀 있다.
    found = os.environ.get("UV") or shutil.which("uv")
    if found:
        return found
    for place in ("~/.local/bin", "~/.cargo/bin", "/opt/homebrew/bin", "/usr/local/bin"):
        path = Path(place).expanduser() / "uv"
        if path.is_file():
            return str(path)
    raise SetupError("uv를 찾지 못했습니다. 환경 변수 `UV`에 uv의 경로를 지정하세요.")


def shorten(lines: list[str]) -> list[str]:
    rest = len(lines) - _MOST_LINES
    shown = [f"- {line}" for line in lines[:_MOST_LINES]]
    return [*shown, f"- 외 {rest}개"] if rest > 0 else shown
