"""프로그램의 폴더. 실행 중인 프로그램의 파일을 업데이트가 바꾸지 않게 한다.

`git clone`으로 받은 폴더에서만 업데이트한다. 서로를 알아보는 잠금과 업데이트가 쓰는 것은 깃
폴더 안의 `OWN`에 둔다. 거기에 있으면 고친 파일로 보이지 않는다. 잠근 프로세스가 갑자기 죽어도
잠금은 저절로 풀린다.

업데이트가 끊겨 파이썬 환경이 깨져 있어도 돌아야 하므로 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from automaticdb.errors import SetupError

#: 지금 도는 코드가 든 폴더.
PACKAGE = Path(__file__).resolve().parent
_ROOT = PACKAGE.parents[1]
OWN = _ROOT / ".git" / "automaticdb"
#: 업데이트가 처음부터 끝까지 혼자 잠근다. 멈춰 둔 서버는 이것이 풀리면 다시 켜진다.
UPDATE_LOCK = OWN / "update.lock"
#: 서버는 도는 동안 함께 잠그고, 업데이트는 프로그램을 바꾸는 동안 혼자 잠근다.
USE_LOCK = OWN / "use.lock"
#: 프로그램을 바꾸는 동안에만 있다. 바꾸는 쪽이 없는데 있으면 바꾸다가 꺼진 것이다.
PLAN = OWN / "swap.json"


def find_checkout() -> Path | None:
    """GitHub에서 받은 폴더. 다른 방법으로 설치했으면 None."""
    is_checkout = _ROOT / "src" / "automaticdb" == PACKAGE and (_ROOT / ".git").is_dir()
    return _ROOT if is_checkout else None


def find_commit() -> str | None:
    """폴더에 있는 프로그램의 커밋. 알 수 없으면 None."""
    root = find_checkout()
    if root is None:
        return None
    try:
        answer = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return answer.stdout.strip() or None


def hold(lock: Path, *, alone: bool) -> int | None:
    """잠근다. 다른 쪽이 잡고 있으면 None. 돌려준 것을 닫으면 풀린다."""
    lock.parent.mkdir(exist_ok=True)
    # 다른 계정이 열 수 있으면 잡고 놓지 않아 서버를 켜지 못하게 할 수 있다.
    place = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(place, (fcntl.LOCK_EX if alone else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(place)
        return None
    except BaseException:
        os.close(place)
        raise
    return place


def is_being_replaced() -> bool:
    """업데이트가 서버를 멈춰 두고 프로그램을 바꾸는 중인가."""
    return not _is_free(USE_LOCK)


def is_updating() -> bool:
    return not _is_free(UPDATE_LOCK)


def _is_free(lock: Path) -> bool:
    with _sharing(lock) as is_free:
        return is_free


@contextlib.contextmanager
def in_use() -> Iterator[bool]:
    """프로그램을 쓰는 동안 업데이트가 바꾸지 못하게 한다. 이미 바꾸는 중이면 False."""
    with _sharing(USE_LOCK) as is_free:
        yield is_free and not PLAN.exists()


@contextlib.contextmanager
def _sharing(lock: Path) -> Iterator[bool]:
    if find_checkout() is None:
        yield True
        return
    try:
        place = hold(lock, alone=False)
    except PermissionError:
        # 남의 폴더에 있는 프로그램을 쓴다. 잠글 수 없지만 쓸 수는 있다.
        yield True
        return
    try:
        yield place is not None
    finally:
        if place is not None:
            os.close(place)


def refuse_while_replaced() -> None:
    """프로그램을 바꾸는 동안 DB에 적은 것은 이전 버전으로 되돌릴 때 없어질 수 있다."""
    if is_being_replaced():
        raise SetupError("업데이트하고 있습니다. 끝난 뒤에 다시 실행하세요.")
    if PLAN.exists():
        raise SetupError(
            "업데이트가 도중에 꺼졌습니다. `automaticdb start`를 실행하면 이전 버전으로 되돌립니다."
        )


def run_again() -> None:
    """지금의 프로세스를, 폴더에 있는 프로그램으로 처음부터 다시 켠다.

    프로세스 번호와 터미널이 그대로다. launchd나 systemd가 켠 것이면 꺼졌다고 보지 않는다.
    """
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
