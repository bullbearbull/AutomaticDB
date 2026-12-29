"""프로그램의 폴더. 실행 중인 프로그램의 파일을 업데이트가 바꾸지 않게 한다.

폴더를 잠가 서로를 알아본다. 잠근 프로세스가 갑자기 죽어도 저절로 풀린다.

- 서버는 도는 동안 `PACKAGE`를 함께 잠그고, 업데이트는 파일을 바꾸는 동안 혼자 잠근다.
- 업데이트는 처음부터 끝까지 `find_checkout`의 폴더를 혼자 잠근다. 멈춰 둔 서버는 이것이 풀리면 다시
  켜진다.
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
PACKAGE = Path(__file__).parent


def find_checkout() -> Path | None:
    """GitHub에서 받은 폴더. 다른 방법으로 설치했으면 None."""
    root = PACKAGE.parents[1]
    is_checkout = root / "src" / "automaticdb" == PACKAGE and (root / ".git").exists()
    return root if is_checkout else None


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


def hold(folder: Path, *, alone: bool) -> int | None:
    """폴더를 잠근다. 다른 쪽이 잡고 있으면 None. 돌려준 것을 닫으면 풀린다."""
    place = os.open(folder, os.O_RDONLY)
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
    return not _is_free(PACKAGE)


def is_updating() -> bool:
    root = find_checkout()
    return root is not None and not _is_free(root)


def _is_free(folder: Path) -> bool:
    place = hold(folder, alone=False)
    if place is None:
        return False
    os.close(place)
    return True


@contextlib.contextmanager
def in_use() -> Iterator[bool]:
    """프로그램을 쓰는 동안 업데이트가 바꾸지 못하게 한다. 이미 바꾸는 중이면 False."""
    place = hold(PACKAGE, alone=False)
    try:
        yield place is not None
    finally:
        if place is not None:
            os.close(place)


def refuse_while_replaced() -> None:
    """프로그램을 바꾸는 동안 DB에 적은 것은 이전 버전으로 되돌릴 때 없어질 수 있다."""
    if is_being_replaced():
        raise SetupError("업데이트하고 있습니다. 끝난 뒤에 다시 실행하세요.")


def run_again() -> None:
    """지금의 프로세스를, 폴더에 있는 프로그램으로 처음부터 다시 켠다.

    프로세스 번호와 터미널이 그대로다. launchd나 systemd가 켠 것이면 꺼졌다고 보지 않는다.
    """
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
