"""화면이 하는 차례대로 CSV를 넣는다."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from tests.conftest import Server


@dataclass
class Load:
    """파일 하나를 표 하나에 넣는 일."""

    server: Server
    text: str
    table: str
    mode: str = "append"
    #: 새 표이면 컬럼마다 다르게 할 것. 이름은 권한 대로 쓴다.
    new: dict[str, dict[str, Any]] | None = None
    subject: dict[str, Any] | None = field(default_factory=lambda: {"answer": "nobody"})
    reading: dict[str, Any] = field(default_factory=dict)
    #: 제목마다 넣을 컬럼. 적지 않은 것은 권한 대로 한다.
    into: dict[str, str | None] = field(default_factory=dict)
    source_name: str = "자료.csv"
    batch_id: int = 0

    @property
    def body(self) -> bytes:
        return self.text.encode()

    def inspect(self) -> dict[str, Any]:
        words = {"name": self.source_name, **self.reading}
        if self.new is None:
            words["table"] = self.table
        found: dict[str, Any] = self.server.ask(f"/v1/loads/inspect?{urlencode(words)}", self.body)
        return found

    def plan(self) -> dict[str, Any]:
        found = self.inspect()
        chosen = "column" if self.new is None else "name"
        plan: dict[str, Any] = {
            "source": {"name": self.source_name, "sha256": hashlib.sha256(self.body).hexdigest()},
            "reading": {"delimiter": found["delimiter"], **self.reading},
            "table": self.table,
            "mode": self.mode,
            "columns": [
                {
                    "index": c["index"],
                    "title": c["title"],
                    "column": self.into.get(c["title"], c[chosen]),
                }
                for c in found["columns"]
            ],
        }
        if self.new is not None:
            plan["new_table"] = {
                "name": self.table,
                "label": f"{self.table} 표",
                "row_meaning": "한 줄",
                "subject": self.subject,
                "columns": [
                    {
                        "name": c["name"],
                        "label": c["title"],
                        "type": c["type"],
                        "replacement": c["replacement"],
                        **self.new.get(c["name"], {}),
                    }
                    for c in found["columns"]
                ],
            }
        return plan

    def open(self) -> tuple[int, dict[str, Any]]:
        status, answer = self.server.call("/v1/loads", self.plan())
        if status == 200:
            self.batch_id = answer["data"]["batch_id"]
        return status, answer

    def send(self) -> tuple[int, dict[str, Any]]:
        return self.server.call(f"/v1/loads/{self.batch_id}/rows", self.body, method="PUT")

    def finish(self, *accept: str) -> tuple[int, dict[str, Any]]:
        return self.server.call(f"/v1/loads/{self.batch_id}/finish", {"accept": list(accept)})

    def run(self, *accept: str) -> dict[str, Any]:
        """끝까지 넣고 결과를 돌려준다."""
        for status, answer in (self.open(), self.send(), self.finish(*accept)):
            assert status == 200, answer
        report: dict[str, Any] = answer["data"]["report"]
        return report

    def undo(self) -> tuple[int, dict[str, Any]]:
        return self.server.call(f"/v1/loads/{self.batch_id}/rollback", b"")
