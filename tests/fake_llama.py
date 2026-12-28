"""`llama-server`인 척한다. 모델을 읽지 않고, 정해 둔 이름을 바로 답한다."""

from __future__ import annotations

import json
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

LABELS = {
    "corp_nm": "회사명",
    "rcpt_dt": "접수일",
    "emp_nm": "직원 이름",
    "tel_no": "전화번호",
    "dept_cd": "부서 코드",
    "bank_acct": "계좌번호",
}
PERSONAL = ("emp_nm", "tel_no")


def place(folder: Path) -> Path:
    """실행할 수 있는 파일로 놓는다. AI 계정이 저장소를 읽지 못할 수 있어 베껴 둔다."""
    code = folder / "fake_llama.py"
    code.write_text(Path(__file__).read_text(encoding="utf-8"), encoding="utf-8")
    program = folder / "llama-server"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{code}" "$@"\n')
    program.chmod(0o755)
    return program


def answer(asked: dict[str, Any]) -> dict[str, Any]:
    shape = asked["response_format"]["json_schema"]["schema"]["properties"]
    columns: dict[str, dict[str, Any]] = {}
    for name, column in shape["columns"]["properties"].items():
        columns[name] = {"personal": name in PERSONAL}
        if "label" in column["properties"]:
            # 모르는 이름은 받은 그대로 적는다.
            columns[name]["label"] = LABELS.get(name, name)
    return {"table": "지은 표 이름", "row": "기록 한 건", "columns": columns}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._say({"status": "ok"})

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        said = json.dumps(answer(asked), ensure_ascii=False)
        choice = {"finish_reason": "stop", "message": {"content": said}}
        self._say({"choices": [choice]})

    def _say(self, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


def main() -> None:
    options = dict(zip(sys.argv[1::2], sys.argv[2::2], strict=False))
    model = Path(options["--model"])
    if model.read_bytes() == b"broken":
        raise SystemExit(1)
    # 짓고 있는 동안을 시험할 때는, 해도 된다는 파일이 생길 때까지 기다린다.
    while model.read_bytes() == b"wait" and not model.with_suffix(".gguf.go").exists():
        time.sleep(0.05)
    socketserver.UnixStreamServer(options["--host"], _Handler).serve_forever()


if __name__ == "__main__":
    main()
