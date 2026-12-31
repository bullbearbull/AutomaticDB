"""같은 PC의 프로세스끼리 소켓으로 묻고 답한다. 한 줄을 보내면 한 줄로 답한다."""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import socket
import socketserver
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

#: 묻는 말과 답이 이보다 길면 받지 않는다.
_LONGEST_QUESTION = 256 * 1024
_LONGEST_ANSWER = 1024 * 1024
_READ_LIMIT_S = 10

Answer = Callable[[dict[str, Any]], dict[str, Any]]
_Shape = TypeVar("_Shape", bound=BaseModel)


class _Handler(socketserver.StreamRequestHandler):
    timeout = _READ_LIMIT_S
    server: Listener

    def handle(self) -> None:
        # 부른 쪽이 기다리다 갔거나 읽을 수 없는 것을 보냈으면 답하지 않는다.
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            asked = json.loads(self.rfile.readline(_LONGEST_QUESTION))
            answer = self.server.answer(asked)
            self.wfile.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")


class Listener(socketserver.ThreadingUnixStreamServer):
    """소켓에서 듣는다. 누가 물을 수 있는지는 소켓을 둔 폴더의 권한으로 정한다."""

    daemon_threads = True

    def __init__(self, path: Path, answer: Answer) -> None:
        self.answer = answer
        path.unlink(missing_ok=True)
        super().__init__(str(path), _Handler)
        path.chmod(0o660)


def on_stop(work: Callable[[], object]) -> None:
    """끄라는 신호가 오면 한 번 부른다. 신호를 받은 자리에서 기다리지 않게 다른 스레드에서 한다."""
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: threading.Thread(target=work).start())


async def ask(
    path: str, body: dict[str, Any], limit_s: float, shape: type[_Shape]
) -> _Shape | None:
    """정해 둔 모양의 답만 받는다. 듣는 쪽이 없거나 제때 답하지 않으면 None."""
    if not path:
        return None
    try:
        async with asyncio.timeout(limit_s):
            reader, writer = await asyncio.open_unix_connection(path, limit=_LONGEST_ANSWER)
            try:
                writer.write(_line(body))
                await writer.drain()
                return shape.model_validate_json(await reader.readline())
            finally:
                writer.close()
    except (OSError, ValueError):
        # 시간이 다 된 것(TimeoutError)도 OSError다.
        return None


def ask_and_wait(
    path: str, body: dict[str, Any], limit_s: float, shape: type[_Shape]
) -> _Shape | None:
    """`ask`와 같다. 비동기가 아닌 곳에서 쓴다."""
    if not path:
        return None
    try:
        with socket.socket(socket.AF_UNIX) as line:
            line.settimeout(limit_s)
            line.connect(path)
            line.sendall(_line(body))
            with line.makefile("rb") as answer:
                return shape.model_validate_json(answer.readline(_LONGEST_ANSWER))
    except (OSError, ValueError):
        return None


def _line(body: dict[str, Any]) -> bytes:
    return json.dumps(body, ensure_ascii=False).encode() + b"\n"
