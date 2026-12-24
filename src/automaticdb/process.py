"""관리 프로세스가 켜는 자식들이 함께 쓰는 것."""

from __future__ import annotations

import os
import signal
import sys
import threading


def say(text: str) -> None:
    """켠 사람의 화면에 알린다."""
    print(f"[automaticdb] {text}", file=sys.stderr, flush=True)


def stop_when_abandoned() -> None:
    """관리 프로세스가 갑자기 죽으면 표준 입력이 닫힌다. 그때 홀로 남지 않고 끝난다."""

    def watch() -> None:
        while os.read(sys.stdin.fileno(), 1):
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=watch, daemon=True).start()
