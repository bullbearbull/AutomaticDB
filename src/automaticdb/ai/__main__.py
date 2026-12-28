"""AI 프로세스. 관리 프로세스가 켠다. 웹이 소켓으로 한 줄을 보내면 한 줄로 답한다."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socketserver
import sys
import threading
from pathlib import Path
from typing import Any

from automaticdb.ai import names
from automaticdb.ai.llama import Abandoned, Llama, NotAnswered
from automaticdb.ai.model import pick, total_memory
from automaticdb.ai.store import Store
from automaticdb.process import stop_when_abandoned

#: 컬럼 30개를 묻는 말보다 넉넉하게 크다.
_LONGEST_LINE = 256 * 1024
_READ_LIMIT_S = 10


class Helper:
    def __init__(self, folder: Path, program: Path | None) -> None:
        self.memory = total_memory()
        model = pick(self.memory)
        self.store = Store(folder, model) if model is not None and program is not None else None
        self.llama = Llama(program, folder) if program is not None else None
        self.is_built = program is not None
        #: 마지막에 부탁받은 이름을 짓지 못했다.
        self.trouble = False

    def answer(self, asked: dict[str, Any]) -> dict[str, Any]:
        match asked["do"]:
            case "use" if self.store is not None:
                self.trouble = False
                self.store.use()
            case "drop" if self.store is not None and self.llama is not None:
                self.llama.abandon()
                self.store.drop()
            case "name":
                return self._name(asked)
        return self._status()

    def _status(self) -> dict[str, Any]:
        if self.store is None:
            why = "small_memory" if self.is_built else "not_built"
            return {"state": "unavailable", "why": why, "memory": self.memory}
        model = self.store.model
        return {
            "state": self.store.state,
            "why": self.store.failure,
            "memory": self.memory,
            "model": model.name,
            "size": model.size,
            "uses": model.uses,
            "done": self.store.done,
            "trouble": self.trouble,
        }

    def _name(self, asked: dict[str, Any]) -> dict[str, Any]:
        if self.store is None or self.llama is None or self.store.state != "ready":
            return {"names": None}
        try:
            said = self.llama.ask(self.store.path, names.question(asked))
            told = names.read(said, asked)
        except Abandoned:
            return {"names": None}
        except (NotAnswered, ValueError, KeyError, TypeError) as error:
            self.trouble = True
            why = str(error) if isinstance(error, NotAnswered) else type(error).__qualname__
            print(f"AI가 이름을 짓지 못했습니다: {why}", file=sys.stderr, flush=True)
            return {"names": None}
        self.trouble = False
        return {"names": told}


class _Handler(socketserver.StreamRequestHandler):
    timeout = _READ_LIMIT_S
    server: _Server

    def handle(self) -> None:
        # 부른 쪽이 기다리다 갔거나 읽을 수 없는 것을 보냈으면 답하지 않는다.
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            asked = json.loads(self.rfile.readline(_LONGEST_LINE))
            answer = self.server.helper.answer(asked)
            self.wfile.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path, helper: Helper) -> None:
        self.helper = helper
        path.unlink(missing_ok=True)
        super().__init__(str(path), _Handler)
        # 폴더에 들어올 수 있는 것은 웹 계정뿐이다.
        path.chmod(0o660)


def main() -> None:
    os.umask(0o077)
    # 조회와 저장이 먼저다.
    os.nice(10)
    folder = Path(sys.argv[1])
    helper = Helper(folder, Path(sys.argv[2]) if len(sys.argv) > 2 else None)
    server = _Server(folder / "ask.sock", helper)
    for number in (signal.SIGTERM, signal.SIGINT):
        # `shutdown`은 도는 것이 끝나기를 기다리므로 다른 스레드에서 부른다.
        signal.signal(number, lambda *_: threading.Thread(target=server.shutdown).start())
    stop_when_abandoned()
    if helper.store is not None:
        helper.store.resume()
    try:
        server.serve_forever()
    finally:
        if helper.llama is not None:
            helper.llama.abandon()


if __name__ == "__main__":
    main()
