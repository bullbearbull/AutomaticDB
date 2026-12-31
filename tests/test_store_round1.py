"""모델 내려받기와 로컬 AI 실행의 경계 상황을 시험한다."""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from automaticdb.ai.llama import Llama
from automaticdb.ai.model import Model
from automaticdb.ai.store import Store
from tests import fake_llama
from tests.conftest import wait_for

_CONTENT = bytes(range(256)) * 40


class _Shop:
    """범위 요청에 어긋난 답을 줄 수 있는 곳."""

    def __init__(self) -> None:
        self.mode = "normal"
        shop = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                start = int(self.headers["Range"].removeprefix("bytes=").removesuffix("-"))
                if shop.mode == "shorter" and start >= 5_000:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */5000")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if shop.mode == "from_start" and start:
                    # 206이라고 하면서 처음부터 다시 준다.
                    body = _CONTENT
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes 0-{len(body) - 1}/{len(body)}")
                else:
                    whole = _CONTENT[:5_000] if shop.mode == "shorter" else _CONTENT
                    body = whole[start:]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range",
                        f"bytes {start}-{len(whole) - 1}/{len(whole)}",
                    )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(body)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def model(self) -> Model:
        return Model(
            name="시험",
            url=f"http://127.0.0.1:{self.server.server_port}/model",
            file="model.gguf",
            size=len(_CONTENT),
            sha256=hashlib.sha256(_CONTENT).hexdigest(),
            uses=0,
            memory=0,
        )


@pytest.fixture
def shop(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Shop]:
    monkeypatch.setattr("automaticdb.ai.store._WAITS_S", (0.01, 0.01))
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    one = _Shop()
    yield one
    one.server.shutdown()


def _settled(store: Store) -> str:
    wait_for(lambda: store.state != "loading", "내려받기")
    return store.state


def test_range_answer_from_the_start_is_not_appended(shop: _Shop, tmp_path: Path) -> None:
    shop.mode = "from_start"
    (tmp_path / "model.gguf.part").write_bytes(_CONTENT[:1_000])
    store = Store(tmp_path, shop.model(), spare=0)
    store.resume()
    assert _settled(store) == "ready"
    assert store.path.read_bytes() == _CONTENT


def test_range_past_a_shorter_file_starts_over(shop: _Shop, tmp_path: Path) -> None:
    shop.mode = "shorter"
    (tmp_path / "model.gguf.part").write_bytes(_CONTENT[:9_000])
    store = Store(tmp_path, shop.model(), spare=0)
    store.resume()
    # 짧아진 파일은 맞는 모델이 아니므로, 네트워크 탓으로 남기지 않고
    # 처음부터 받아 보고 파일이 다르다고 해야 한다.
    assert _settled(store) == "failed"
    assert store.failure == "wrong_file"


def test_ask_after_abandon_starts_the_server_again() -> None:
    with tempfile.TemporaryDirectory(prefix="adb", dir="/tmp") as folder:
        place = Path(folder)
        model = place / "model.gguf"
        model.touch()
        llama = Llama(fake_llama.place(place), place, idle_s=60)
        body: dict[str, Any] = {
            "response_format": {
                "json_schema": {"schema": {"properties": {"columns": {"properties": {}}}}}
            }
        }
        assert "지은 표 이름" in llama.ask(model, body)
        llama.abandon()
        # 끈 직후에 다시 물어도 죽어 가는 서버에 묻지 않고 새로 켜야 한다.
        assert "지은 표 이름" in llama.ask(model, body)
        llama.rest()
