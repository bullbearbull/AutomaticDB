"""`llama-server`를 일이 있을 때만 켜고, 쉬면 끈다."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

from automaticdb.postgres import child_environment

#: 모델을 읽는 데에 걸리는 시간. 느린 디스크에서 5GB를 처음 읽을 때까지 기다린다.
READY_LIMIT_S = 180.0
#: 한 번에 묻는 컬럼을 느린 컴퓨터가 모두 답할 만큼.
ANSWER_LIMIT_S = 480.0
#: 이만큼 쉬면 꺼서 메모리를 돌려준다.
_IDLE_S = 300.0

#: tools/build_llama.py가 만든 것을 두는 자리.
_BUNDLED = Path(__file__).parents[1] / "_llama" / "llama-server"


class NotAnswered(Exception):
    """켜지지 않았거나, 제때 답하지 않았거나, 쓸 수 없는 답을 했다."""


class Abandoned(NotAnswered):
    """이쪽에서 그만두게 했다."""


def find_llama() -> Path | None:
    """`llama-server`의 자리. 없으면 AI 없이 돈다."""
    # 다른 폴더에서 켜므로 끝까지 적힌 경로로 바꾼다.
    chosen = Path(os.environ.get("AUTOMATICDB_LLAMA") or _BUNDLED).absolute()
    return chosen if chosen.is_file() else None


class _NotStarted(OSError):
    pass


class _Local(HTTPConnection):
    """소켓 파일로 붙는 HTTP. 다른 컴퓨터에서는 닿을 수 없다."""

    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self._path))


class Llama:
    def __init__(self, program: Path, folder: Path, *, idle_s: float = _IDLE_S) -> None:
        self._program = program
        self._socket = folder / "llama.sock"
        self._idle_s = idle_s
        # 한 번에 하나씩 답한다. 모델 하나가 메모리와 프로세서를 거의 다 쓴다.
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._timer: threading.Timer | None = None
        self._is_abandoned = False

    def ask(self, model: Path, body: dict[str, Any]) -> str:
        with self._lock:
            self._keep()
            self._is_abandoned = False
            try:
                if self._process is None or self._process.poll() is not None:
                    self._start(model)
                said = self._call("POST", "/v1/chat/completions", body, ANSWER_LIMIT_S)
                choice = json.loads(said)["choices"][0]
                if choice["finish_reason"] != "stop":
                    raise ValueError("답이 끝나지 않았다")
                content: str = choice["message"]["content"]
                return content
            except (OSError, HTTPException, ValueError, KeyError, IndexError) as error:
                # 답을 기다리다 만 것이 남아 다음 답을 늦추지 않게 끈다.
                self._stop()
                if self._is_abandoned:
                    raise Abandoned from error
                raise NotAnswered(_kind(error)) from error
            finally:
                if self._process is not None:
                    self._timer = threading.Timer(self._idle_s, self.rest)
                    self._timer.daemon = True
                    self._timer.start()

    def rest(self) -> None:
        with self._lock:
            self._keep()
            self._stop()

    def abandon(self) -> None:
        """답을 기다리는 쪽이 있어도 바로 끈다. 저장할 것이 없어 강제로 끝내도 된다."""
        process = self._process
        self._is_abandoned = True
        if process is not None:
            process.kill()
            # 죽어 가는 서버에 다음 질문이 닿지 않게 끝날 때까지 기다린다.
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(10)

    def _keep(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _start(self, model: Path) -> None:
        self._stop()
        self._socket.unlink(missing_ok=True)
        self._process = subprocess.Popen(
            [
                str(self._program),
                *("--model", str(model)),
                *("--host", str(self._socket)),
                *("--ctx-size", "8192"),
                *("--parallel", "1"),
                *("--threads", str(_threads())),
                # 물었던 것을 메모리에 모아 두지 않는다.
                *("--cache-ram", "0"),
                *("--reasoning", "off"),
                "--offline",
                "--no-ui",
                "--no-slots",
            ],
            env=child_environment(),
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + READY_LIMIT_S
        while self._process.poll() is None and time.monotonic() < deadline:
            with contextlib.suppress(OSError, HTTPException):
                self._call("GET", "/health", None, 5)
                return
            time.sleep(0.2)
        raise _NotStarted

    def _call(self, method: str, path: str, body: dict[str, Any] | None, timeout: float) -> bytes:
        with contextlib.closing(_Local(self._socket, timeout)) as conn:
            sent = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
            conn.request(method, path, sent, {"Content-Type": "application/json"})
            answer = conn.getresponse()
            said = answer.read()
            if answer.status != 200:
                raise OSError(f"{answer.status}로 답했다")
            return said

    def _stop(self) -> None:
        if self._process is None:
            return
        self._process.terminate()
        try:
            self._process.wait(10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._process = None


def _kind(error: Exception) -> str:
    """기록에 남길 까닭. 답의 문구에는 데이터의 이름이 섞이므로 종류만 적는다."""
    return "켜지지 않았습니다" if isinstance(error, _NotStarted) else type(error).__qualname__


def _threads() -> int:
    """웹과 DB가 멈칫하지 않게 하나는 남긴다."""
    return max(1, min(8, (os.cpu_count() or 2) - 1))
