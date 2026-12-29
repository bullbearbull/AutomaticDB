"""관리 프로세스와 그것이 켜는 자식들이 함께 쓰는 것."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import socket
import sys
import threading
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import Any

from automaticdb.errors import SetupError


def say(text: str) -> None:
    """켠 사람의 화면에 알린다. 터미널이 닫혀 알릴 곳이 없어도 하던 일은 이어 간다."""
    if sys.stderr is None:
        return
    # 쓰지 못한 글이 버퍼에 남으면 끝날 때 다시 틀리므로 바로 쓴다.
    with contextlib.suppress(OSError):
        os.write(sys.stderr.fileno(), f"[automaticdb] {text}\n".encode())


def ask_health(port: int) -> dict[str, Any] | None:
    """실행 중인 웹이 스스로 알리는 상태. 답하지 않으면 None."""
    # 시스템에 정해 둔 프록시를 거치지 않고 바로 묻는다.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://localhost:{port}/v1/health", timeout=10) as answer:
            health: dict[str, Any] = json.load(answer)
            return health
    except (OSError, HTTPException, ValueError):
        return None


def sync_folder(folder: Path) -> None:
    """폴더 안에서 이름을 바꾼 것이 갑자기 꺼져도 남게 한다."""
    place = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(place)
    finally:
        os.close(place)


def open_local(port: int) -> list[socket.socket]:
    """이 PC에서만 닿는 두 주소를 함께 연다.

    `localhost`는 IPv4와 IPv6의 두 주소를 뜻하고, 브라우저는 어느 쪽으로든 온다. 그래서 하나라도
    다른 프로그램이 쓰고 있으면 열지 않는다. IPv6가 없는 PC에서는 IPv4만 연다.
    """
    opened: list[socket.socket] = []
    for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            opened.append(socket.create_server((address, port), family=family))
        except OSError as error:
            if opened and error.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
                continue
            for one in opened:
                one.close()
            reason = os.strerror(error.errno) if error.errno else str(error)
            raise SetupError(
                f"{port}번 포트를 쓸 수 없습니다({reason}). --port로 다른 번호를 고르세요."
            ) from error
    return opened


def stop_when_abandoned() -> None:
    """관리 프로세스가 갑자기 죽으면 표준 입력이 닫힌다. 그때 홀로 남지 않고 끝난다."""

    def watch() -> None:
        while os.read(sys.stdin.fileno(), 1):
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=watch, daemon=True).start()
