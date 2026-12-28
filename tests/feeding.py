"""토큰을 가진 프로그램처럼 자료를 보낸다."""

from __future__ import annotations

import gzip
import hashlib
import itertools
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from tests.conftest import Server
from tests.device import Device

_runs = itertools.count(1)
#: 보낸 차례가 수집한 차례다.
_clock = itertools.count(1)
_START = datetime(2026, 1, 1, tzinfo=UTC)

Row = Sequence[str | None]


def moment(minutes: int) -> str:
    return (_START + timedelta(minutes=minutes)).isoformat()


def hours_from_now(hours: int) -> str:
    """지금 넣는 파일보다 앞이나 뒤에 수집한 때."""
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


@dataclass
class Piece:
    """조각 하나. 적지 않은 것은 흔한 모양으로 채운다."""

    dataset: str
    columns: Sequence[str]
    rows: Sequence[Row]
    keys: Sequence[str] = ()
    mode: str = "upsert"
    slice: str = "all"
    run_id: str = field(default_factory=lambda: f"run_{next(_runs)}")
    piece_no: int = 1
    collected_at: str = field(default_factory=lambda: moment(next(_clock)))
    target: str = ""
    #: 알림의 표에 더 적거나 바꿀 것.
    table: dict[str, Any] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)
    #: 컬럼마다 다르게 적을 것.
    types: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def lines(self) -> bytes:
        return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in self.rows).encode()

    @property
    def told(self) -> dict[str, Any]:
        return {
            "format_version": "1",
            "source": {
                "service": "collector",
                "dataset": self.dataset,
                "run_id": self.run_id,
                "piece_no": self.piece_no,
                "slice": self.slice,
                "collected_at": self.collected_at,
                "content_sha256": hashlib.sha256(self.lines).hexdigest(),
                **self.source,
            },
            "tables": [
                {
                    "target_table": self.target or self.dataset,
                    "increment_mode": self.mode,
                    "primary_key": [] if self.mode == "replace" else list(self.keys),
                    "upsert_keys": list(self.keys),
                    "rows_read": len(self.rows),
                    "row_count": len(self.rows),
                    "columns": [
                        {
                            "target_column": name,
                            "source_column": name,
                            "type": "text",
                            "nullable": name not in self.keys,
                            **self.types.get(name, {}),
                        }
                        for name in self.columns
                    ],
                    **self.table,
                }
            ],
        }

    @property
    def body(self) -> bytes:
        return json.dumps(self.told, ensure_ascii=False).encode() + b"\n" + self.lines


class Program:
    """넣기 전용 토큰을 가진 프로그램."""

    def __init__(self, server: Server, headers: dict[str, str]) -> None:
        self.server = server
        self.headers = headers

    def call(
        self, path: str, body: Any = None, method: str | None = None, **headers: str
    ) -> tuple[int, dict[str, Any]]:
        extra = {name.replace("_", "-"): value for name, value in headers.items()}
        status, answer, _ = self.server.send(path, body, {**self.headers, **extra}, method)
        return status, answer

    def describe(self, *datasets: dict[str, Any], **change: Any) -> tuple[int, dict[str, Any]]:
        """행을 보내기 전에 데이터의 이름과 뜻을 알린다."""
        told = [{"target": one["dataset"], **one} for one in datasets]
        body = {"format_version": "1", "service": "collector", "datasets": told, **change}
        return self.call("/v1/batches/datasets", body)

    def send(self, *pieces: Piece, zipped: bool = False) -> list[dict[str, Any]]:
        body = b"".join(piece.body for piece in pieces)
        if zipped:
            status, answer = self.call(
                "/v1/batches/pieces", gzip.compress(body), Content_Encoding="gzip"
            )
        else:
            status, answer = self.call("/v1/batches/pieces", body)
        assert status == 200, answer
        answers: list[dict[str, Any]] = answer["data"]["pieces"]
        return answers

    def one(self, piece: Piece) -> dict[str, Any]:
        (answer,) = self.send(piece)
        return answer


class Office:
    """기기를 둘 등록한 사람. 토큰을 내주고 자료를 확정한다."""

    def __init__(self, server: Server) -> None:
        self.server = server
        server.start()
        self.device = server.register()
        assert server.add_device(self.device, Device(server.origin))[0] == 200

    def issue(self, *targets: str, **change: Any) -> tuple[int, dict[str, Any]]:
        body = {
            "action": "token.issue",
            "label": "수집",
            "abilities": ["data:load"],
            "tables": list(targets),
            **change,
        }
        return self.server.change(self.device, **body)

    def program(self, *targets: str, **change: Any) -> Program:
        status, answer = self.issue(*targets, **change)
        assert status == 200, answer
        return Program(self.server, {"Authorization": f"Bearer {answer['data']['token']}"})

    def feeds(self) -> dict[str, Any]:
        return self.server.ask("/v1/feeds")

    def feed(self, dataset: str) -> dict[str, Any]:
        found: list[dict[str, Any]] = self.feeds()["feeds"]
        (feed,) = [feed for feed in found if feed["dataset"] == dataset]
        return feed

    def plan(self, dataset: str, **change: Any) -> dict[str, Any]:
        """온 모양대로 새 표를 만드는 확정."""
        feed = self.feed(dataset)
        shape = feed["proposal"]
        whole = shape["mode"] == "replace"
        columns = [
            {
                "name": c["name"],
                "label": c["source"],
                "type": c["type"],
                "is_key": not whole and c["name"] in shape["keys"],
                "sensitivity": "L0",
            }
            for c in shape["columns"]
        ]
        return {
            "table": feed["target"],
            "new_table": {
                "name": feed["target"],
                "label": feed["target"],
                "subject": {"answer": "nobody"},
                "columns": columns,
            },
            "mode": shape["mode"],
            "group_by": shape["keys"] if whole else [],
            "columns": [{"name": c["name"], "column": c["name"]} for c in shape["columns"]],
            **change,
        }

    def settle(self, **plans: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """자료들을 한 번에 확정한다."""
        feeds = [self.choice(one, plans[one]) for one in plans]
        return self.server.call("/v1/feeds/confirm", {"feeds": feeds})

    def choice(self, dataset: str, plan: dict[str, Any]) -> dict[str, Any]:
        """지금 목록에 보이는 자료를 이렇게 확정하겠다는 것."""
        feed = self.feed(dataset)
        seen = {
            one: feed[one] for one in ("feed_id", "confirmed_at", "proposed_at", "described_at")
        }
        return seen | {"plan": plan}

    def filled(self, dataset: str, *what: str) -> list[list[Any]]:
        """물어 둔 컬럼마다, 사람보다 먼저 채워 둔 것."""
        columns = self.feed(dataset)["proposal"]["columns"]
        return [[column["filled"][one] for one in what] for column in columns]

    def confirm(self, dataset: str, plan: dict[str, Any] | None = None) -> None:
        status, answer = self.settle(**{dataset: plan or self.plan(dataset)})
        assert status == 200, answer

    def start(self, program: Program, piece: Piece) -> dict[str, Any]:
        """처음 보내고, 온 대로 확정하고, 다시 보낸다."""
        assert program.one(piece)["reasons"] == ["new_table"]
        self.confirm(piece.dataset)
        answer = program.one(piece)
        assert answer["state"] == "loaded", answer
        return answer

    def accept(self, batch_id: int, *stops: str, **counts: int) -> None:
        """멈춘 조각을 보고 넣기로 한다. 적지 않은 수는 0으로 봤다."""
        (report,) = [w["report"] for w in self.feeds()["waiting"] if w["batch_id"] == batch_id]
        seen = {"stops": stops, "changed": 0, "deleted": 0, "left_out": 0, **counts}
        seen |= {name: report[name] for name in ("vanished", "losing") if name in report}
        self.server.ask(f"/v1/feeds/pieces/{batch_id}/accept", seen)
