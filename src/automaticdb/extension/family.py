"""켠 프로그램이 다시 켠 것까지 빠짐없이 끝낸다.

문서를 바꾸는 도구를 따로 켜는 확장처럼, 켠 것 하나만 끝내면 나머지가 홀로 남아 계속 돈다.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping

from automaticdb.postgres import child_environment

_PR_SET_CHILD_SUBREAPER = 36
_ROUNDS = 50


def adopt() -> None:
    """어미가 먼저 끝난 손자도 이 프로세스 밑에 남게 한다. 그래야 찾아서 끝낼 수 있다(리눅스)."""
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)


def clear_dead(own: int | None) -> None:
    """맡은 손자 가운데 끝난 것을 치운다. 직접 켠 `own`은 켠 쪽이 치운다."""
    if sys.platform != "linux":
        return
    with contextlib.suppress(ChildProcessError):
        while gone := os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            if gone.si_pid == own:
                return
            os.waitpid(gone.si_pid, 0)


def descendants(top: int) -> dict[int, str]:
    """`top`이 켠 것과, 그것들이 다시 켠 것. 값은 켜진 때다."""
    return _find(top, with_group=False, also={})


def end_descendants(
    top: int, *, with_group: bool = False, also: Mapping[int, str] | None = None
) -> bool:
    """`top`이 켠 것과, 그것들이 다시 켠 것을 모두 끝낸다. `top`은 그대로 둔다.

    `with_group`이면 `top`이 이끄는 무리에 든 것도 끝낸다. 어미가 먼저 끝나 이어진 데를 찾을 수 없는
    것도 무리는 그대로다. `also`는 앞서 `descendants`로 알아 둔 것이다.
    """
    for _ in range(_ROUNDS):
        left = _find(top, with_group=with_group, also=also or {})
        if not left:
            return True
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.02)
    return False


def _find(top: int, *, with_group: bool, also: Mapping[int, str]) -> dict[int, str]:
    with subprocess.Popen(
        ["ps", "-Ao", "pid=,ppid=,pgid=,stat=,lstart="],
        env=child_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    ) as look:
        assert look.stdout is not None
        rows = [line.split(None, 4) for line in look.stdout]
    # 끝났지만 치우지 않은 것(Z)과 방금 물어본 것은 뺀다.
    alive = {
        int(pid): (int(parent), int(group), started.strip())
        for pid, parent, group, state, started in rows
        if not state.startswith("Z") and int(pid) not in (top, look.pid)
    }
    found = {
        pid
        for pid, (_, group, started) in alive.items()
        # 번호는 다시 쓰인다. 켜진 때까지 같아야 그것이다.
        if (with_group and group == top) or also.get(pid) == started
    }
    parents = {top} | found
    while parents:
        parents = {pid for pid, (parent, _, _) in alive.items() if parent in parents} - found
        found |= parents
    return {pid: alive[pid][2] for pid in found}
