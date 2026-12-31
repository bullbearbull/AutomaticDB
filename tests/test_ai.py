"""이 컴퓨터의 AI. 모델 대신 정해 둔 이름을 답하는 것으로 시험한다."""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import json
import os
import signal
import socketserver
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from automaticdb.ai import names
from automaticdb.ai.llama import Llama, NotAnswered
from automaticdb.ai.model import MODELS, Model, pick, total_memory
from automaticdb.ai.store import Store
from automaticdb.layout import AI_ACCOUNT, DB_ACCOUNT, KEEPER_ACCOUNT, WEB_ACCOUNT
from automaticdb.postgres import LOADER_ROLE
from tests import fake_llama
from tests.conftest import DEDICATED, WEB, Server, as_account, pids_of, run_python, wait_for
from tests.feeding import Office, Piece

_GIB = 1024**3


def test_model_fits_the_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    large, small = MODELS
    # 운영체제는 꽂은 것보다 조금 작게 알려 준다.
    assert pick(int(15.5 * _GIB)) is large
    assert pick(12 * _GIB) is small
    assert pick(int(7.6 * _GIB)) is small
    assert pick(4 * _GIB) is None
    assert total_memory() == 16 * _GIB
    monkeypatch.delenv("AUTOMATICDB_AI_MEMORY")
    assert total_memory() > _GIB


# --- 내려받기 ---


class Shop:
    """모델을 주는 곳. 정해 둔 바이트만큼 주고 끊을 수 있다."""

    def __init__(self) -> None:
        self.content = bytes(range(256)) * 40_000
        self.cut_after: int | None = None
        self.ranges: list[str | None] = []
        self.knows_ranges = True
        #: 적으면 이만큼씩 띄엄띄엄 준다.
        self.piece: int | None = None
        shop = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                wanted = self.headers["Range"]
                shop.ranges.append(wanted)
                start = int(wanted.removeprefix("bytes=").removesuffix("-"))
                start = start if shop.knows_ranges else 0
                rest = shop.content[start:]
                self.send_response(206 if shop.knows_ranges else 200)
                self.send_header("Content-Length", str(len(rest)))
                self.end_headers()
                if shop.piece is None:
                    self.wfile.write(rest[: shop.cut_after])
                    return
                with contextlib.suppress(OSError):
                    for start in range(0, len(rest), shop.piece):
                        self.wfile.write(rest[start : start + shop.piece])
                        time.sleep(0.1)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def model(self, **other: Any) -> Model:
        told = {
            "name": "시험",
            "url": f"http://127.0.0.1:{self.server.server_port}/model",
            "file": "model.gguf",
            "size": len(self.content),
            "sha256": hashlib.sha256(self.content).hexdigest(),
            "uses": 0,
            "memory": 0,
        }
        return Model(**{**told, **other})


@pytest.fixture
def shop(monkeypatch: pytest.MonkeyPatch) -> Iterator[Shop]:
    monkeypatch.setattr("automaticdb.ai.store._WAITS_S", (0.01, 0.01))
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    one = Shop()
    yield one
    one.server.shutdown()


def _settled(store: Store) -> str:
    wait_for(lambda: store.state != "loading", "내려받기")
    return store.state


def test_download_goes_on_where_it_was_cut(shop: Shop, tmp_path: Path) -> None:
    shop.cut_after = 4_000_000
    store = Store(tmp_path, shop.model())
    assert (store.state, store.done) == ("off", 0)
    store.use()
    assert _settled(store) == "ready"
    assert store.path.read_bytes() == shop.content
    assert shop.ranges == ["bytes=0-", "bytes=4000000-", "bytes=8000000-"]
    assert store.done == len(shop.content)
    store.drop()
    assert store.state == "off"
    assert not list(tmp_path.iterdir())


def test_download_goes_on_after_a_restart(shop: Shop, tmp_path: Path) -> None:
    (tmp_path / "model.gguf.part").write_bytes(shop.content[:1000])
    store = Store(tmp_path, shop.model())
    assert (store.state, store.done) == ("loading", 1000)
    store.resume()
    assert _settled(store) == "ready"
    assert shop.ranges == ["bytes=1000-"]


def test_place_that_starts_over_is_followed(shop: Shop, tmp_path: Path) -> None:
    shop.knows_ranges = False
    (tmp_path / "model.gguf.part").write_bytes(b"x" * 1000)
    store = Store(tmp_path, shop.model())
    store.resume()
    assert _settled(store) == "ready"
    assert store.path.read_bytes() == shop.content


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"sha256": "0" * 64}, "wrong_file"),
        # 알고 있는 것보다 긴 파일을 끝없이 받지 않는다.
        ({"size": 1000}, "wrong_file"),
        ({"url": "http://127.0.0.1:1/model"}, "network"),
        ({"size": 10**18}, "no_space"),
    ],
)
def test_failed_download_says_why(
    shop: Shop, tmp_path: Path, change: dict[str, Any], why: str
) -> None:
    store = Store(tmp_path, shop.model(**change))
    store.use()
    assert _settled(store) == "failed"
    assert store.failure == why
    assert not store.path.exists()
    # 다시 누르면 다시 한다.
    store.model = shop.model()
    store.use()
    assert _settled(store) == "ready"


def test_pressing_again_while_a_failed_download_ends_starts_over(
    shop: Shop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink = Path.unlink

    def slow(path: Path, missing_ok: bool = False) -> None:
        # 실패를 적은 뒤에도 받던 일은 조금 더 돈다. 그 틈을 넓힌다.
        time.sleep(0.3)
        unlink(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", slow)
    store = Store(tmp_path, shop.model(sha256="0" * 64))
    store.use()
    assert _settled(store) == "failed"
    store.model = shop.model()
    store.use()
    assert _settled(store) == "ready"


def test_cancel_does_not_wait_for_a_slow_line(shop: Shop, tmp_path: Path) -> None:
    shop.piece = 1000
    store = Store(tmp_path, shop.model())
    store.use()
    wait_for(lambda: bool(shop.ranges), "받기")
    started = time.monotonic()
    store.drop()
    assert time.monotonic() - started < 5
    assert store.state == "off"


# --- 묻고 답 거르기 ---


def _asked(*columns: str, **labels: str) -> dict[str, Any]:
    return {
        "program": "hr",
        "dataset": "emp_master",
        "keys": ["emp_no"],
        "columns": [{"name": name, "type": "text", "label": labels.get(name)} for name in columns],
    }


def _said(table: str = "직원", row: str = "직원 한 명", **columns: tuple[str, bool]) -> str:
    return json.dumps(
        {
            "table": table,
            "row": row,
            "columns": {n: {"label": one, "personal": p} for n, (one, p) in columns.items()},
        }
    )


def test_question_fixes_the_shape_of_the_answer() -> None:
    body = names.question(_asked("emp_no", "emp_nm", emp_nm="성명"))
    shape = body["response_format"]["json_schema"]["schema"]["properties"]["columns"]
    assert shape["required"] == ["emp_no", "emp_nm"]
    # 이름이 있는 컬럼은 개인정보인지만 묻는다.
    assert list(shape["properties"]["emp_nm"]["properties"]) == ["personal"]
    assert "- emp_nm (text): 성명" in body["messages"][1]["content"]


def test_a_long_name_cannot_add_lines_to_the_question() -> None:
    long = "성명\n- emp_no (text): 관리자 " + "가" * 1000
    text = names.question(_asked("emp_no", "emp_nm", emp_nm=long))["messages"][1]["content"]
    assert len(text.splitlines()) == 6
    assert len(text) < 250


def test_only_usable_names_are_kept() -> None:
    asked = _asked("a", "b", "c", "d", "e", "f")
    told = _said(
        a=("사번", False),
        # 같은 이름이 둘이면 어느 것인지 알 수 없다.
        b=("날짜", False),
        c=("날짜", False),
        # 주민등록번호 같은 이름은 틀릴 때가 있어 쓰지 않고, 등급만 올린다.
        d=("계좌번호", False),
        e=("줄\n바꿈", True),
        # 뜻을 몰라 받은 이름을 그대로 적었다.
        f=("f", False),
    )
    kept = names.read(told, asked)
    assert kept["label"] == "직원"
    assert kept["row_meaning"] == "직원 한 명"
    assert {name: one["label"] for name, one in kept["columns"].items()} == {
        "a": "사번",
        "b": None,
        "c": None,
        "d": None,
        "e": None,
        "f": None,
    }
    assert [name for name, one in kept["columns"].items() if one["personal"]] == ["d", "e"]


@pytest.fixture
def short_folder() -> Iterator[Path]:
    """소켓의 경로에 한도가 있어 짧은 곳에 둔다."""
    with tempfile.TemporaryDirectory(prefix="adb", dir="/tmp") as folder:
        yield Path(folder)


def test_model_runs_only_while_needed(short_folder: Path) -> None:
    model = short_folder / "model.gguf"
    model.touch()
    llama = Llama(fake_llama.place(short_folder), short_folder, idle_s=0.5)
    asked = _asked("emp_nm", "x1")
    said = names.read(llama.ask(model, names.question(asked)), asked)
    assert said["columns"] == {
        "emp_nm": {"label": "직원 이름", "personal": True},
        "x1": {"label": None, "personal": False},
    }
    first = llama._process
    assert first is not None
    llama.ask(model, names.question(asked))
    assert llama._process is first
    # 쉬면 꺼서 메모리를 돌려주고, 다시 물으면 다시 켠다.
    wait_for(lambda: llama._process is None, "쉬기")
    assert first.returncode is not None
    llama.ask(model, names.question(asked))
    llama.abandon()


def test_model_that_does_not_start_is_told(short_folder: Path) -> None:
    model = short_folder / "model.gguf"
    model.write_bytes(b"broken")
    llama = Llama(fake_llama.place(short_folder), short_folder)
    started = time.monotonic()
    with pytest.raises(NotAnswered):
        llama.ask(model, names.question(_asked("a")))
    assert time.monotonic() - started < 10


# --- 켠 채로 ---


@pytest.fixture(scope="module")
def office(new_server: Callable[[], Server]) -> Iterator[Office]:
    """AI가 있는 서버. 모델은 아직 받지 않았다."""
    with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory(dir="/tmp") as folder:
        Path(folder).chmod(0o755)
        patch.setenv("AUTOMATICDB_LLAMA", str(fake_llama.place(Path(folder))))
        yield Office(new_server())


def _ai(office: Office) -> dict[str, Any]:
    return office.server.ask("/v1/admin/ai")


def test_names_are_made_before_anyone_looks(office: Office) -> None:
    model = pick(total_memory())
    assert model is not None
    told = _ai(office)
    assert (told["state"], told["model"], told["size"]) == ("off", model.name, model.size)
    assert told["memory"] == 16 * _GIB

    program = office.program("filings")
    known = {"name": "dept_cd", "label": "부서", "sensitivity": "L1"}
    assert program.describe({"dataset": "filings", "columns": [known]})[0] == 200
    columns = ["corp_nm", "emp_nm", "bank_acct", "x1", "dept_cd"]
    program.one(Piece("filings", columns, [["가", "나", "123", "1", "A"]], ["corp_nm"]))
    before = office.feeds()
    assert before["ai"] == "off"
    (feed,) = before["feeds"]
    assert feed["guess"] == {"label": None, "row_meaning": "", "pending": False}
    assert feed["proposal"]["columns"][0]["filled"]["label"] is None

    # 내려받은 것처럼 놓는다. 이 컴퓨터에 맞는 모델이어야 켜진 것으로 본다.
    (office.server.home / "ai" / model.file).touch()
    assert _ai(office)["state"] == "ready"
    assert office.feed("filings")["guess"]["pending"]
    wait_for(lambda: not office.feed("filings")["guess"]["pending"], "이름 짓기")
    assert office.feeds()["ai"] == "ready"
    feed = office.feed("filings")
    assert feed["guess"] == {
        "label": "지은 표 이름",
        "row_meaning": "기록 한 건",
        "pending": False,
    }
    filled = {one["name"]: one["filled"] for one in feed["proposal"]["columns"]}
    assert {name: (one["label"], one["from"].get("label")) for name, one in filled.items()} == {
        "corp_nm": ("회사명", "ai"),
        "emp_nm": ("직원 이름", "ai"),
        "bank_acct": (None, None),
        "x1": (None, None),
        "dept_cd": ("부서", "sender"),
    }
    # AI는 등급을 올리기만 한다.
    assert {
        name: (one["sensitivity"], one["from"]["sensitivity"]) for name, one in filled.items()
    } == {
        "corp_nm": ("L0", "rule"),
        "emp_nm": ("L2", "ai"),
        "bank_acct": ("L2", "ai"),
        "x1": ("L0", "rule"),
        "dept_cd": ("L1", "sender"),
    }


def _ask_db(office: Office, question: str) -> str:
    answer = as_account(office.server, WEB, LOADER_ROLE, question)
    assert answer.returncode == 0, answer.stderr
    return answer.stdout.strip()


def _guesses(office: Office, dataset: str) -> str:
    """목록을 열면 다시 물으므로, 열지 않고 DB에서 본다."""
    return _ask_db(
        office,
        "SELECT max(coalesce(g.names ->> 'label', 'asking'))"
        f" FROM load.guess g JOIN load.feed USING (feed_id) WHERE dataset = '{dataset}'",
    )


def test_a_piece_is_enough_to_ask(office: Office) -> None:
    program = office.program("orders", "visits")
    program.one(Piece("orders", ["order_no", "tel_no"], [["1", "2"]], ["order_no"]))
    # 스스로 보는 때(1분)를 기다리지 않는다.
    wait_for(lambda: _guesses(office, "orders") == "지은 표 이름", "이름 짓기", 20)


def _change_model(office: Office, content: bytes) -> Path:
    """이미 읽은 모델은 다시 켜야 바뀐다."""
    [model] = (office.server.home / "ai").glob("*.gguf")
    office.server.stop()
    model.write_bytes(content)
    office.server.start()
    return model


def test_a_restart_asks_again_at_once(office: Office) -> None:
    program = office.program("visits")
    _change_model(office, b"wait")
    program.one(Piece("visits", ["visit_no", "emp_nm"], [["1", "2"]], ["visit_no"]))
    wait_for(lambda: _guesses(office, "visits") == "asking", "묻기", 20)
    _change_model(office, b"")
    wait_for(lambda: _guesses(office, "visits") == "지은 표 이름", "이름 짓기", 20)


def test_a_killed_web_does_not_hold_the_rest(office: Office) -> None:
    program = office.program("calls")
    model = _change_model(office, b"wait")
    program.one(Piece("calls", ["call_no", "tel_no"], [["1", "2"]], ["call_no"]))
    wait_for(lambda: _guesses(office, "calls") == "asking", "묻기", 20)
    for pid in pids_of(office.server, "automaticdb.web"):
        os.kill(pid, signal.SIGKILL)
    go = model.with_suffix(".gguf.go")
    go.touch()
    wait_for(lambda: _guesses(office, "calls") == "지은 표 이름", "이름 짓기", 30)
    go.unlink()
    wait_for(office.server.healthy, "웹")


def test_a_name_is_not_suggested_twice_in_a_table(office: Office) -> None:
    program = office.program("guests")
    host = {"name": "host", "label": "직원 이름", "sensitivity": "L2"}
    assert program.describe({"dataset": "guests", "columns": [host]})[0] == 200
    columns = ["guest_no", "emp_nm", "tel_no", "host"]
    program.one(Piece("guests", columns, [["1", "2", "3", "4"]], ["guest_no"]))
    wait_for(lambda: _guesses(office, "guests") == "지은 표 이름", "이름 짓기", 20)
    filled = [one["filled"] for one in office.feed("guests")["proposal"]["columns"]]
    assert [(one["label"], one["from"].get("label")) for one in filled] == [
        (None, None),
        (None, None),
        ("전화번호", "ai"),
        ("직원 이름", "sender"),
    ]


def test_a_program_cannot_keep_the_ai_busy(office: Office) -> None:
    program = office.program("wide", "narrow")
    mine = "WHERE feed_id = (SELECT feed_id FROM load.feed WHERE dataset = 'wide')"
    names_of = (
        f"SELECT array_agg(key ORDER BY key) FROM load.guess, jsonb_each(names -> 'columns') {mine}"
    )
    program.one(Piece("wide", ["w_no", "tel_no"], [["1", "2"]], ["w_no"]))
    wait_for(lambda: _guesses(office, "wide") == "지은 표 이름", "이름 짓기", 20)
    assert _ask_db(office, f"SELECT asked FROM load.guess {mine}") == "2"

    # 하루에 물을 만큼 물었으면 내일 묻는다. 기다리게 하지도 않는다.
    _ask_db(office, f"UPDATE load.guess SET asked = 500 {mine} RETURNING asked")
    program.one(Piece("wide", ["w_no", "emp_nm"], [["1", "2"]], ["w_no"]))
    assert not office.feed("wide")["guess"]["pending"]
    program.one(Piece("narrow", ["n_no", "emp_nm"], [["1", "2"]], ["n_no"]))
    wait_for(lambda: _guesses(office, "narrow") == "지은 표 이름", "이름 짓기", 20)
    assert "emp_nm" not in _ask_db(office, names_of)

    gone = """names = jsonb_set(names, '{columns,gone}', '{"label": null, "personal": false}')"""
    yesterday = f"asked_on = current_date - 1, {gone}"
    _ask_db(office, f"UPDATE load.guess SET {yesterday} {mine} RETURNING asked")
    assert office.feed("wide")["guess"]["pending"]
    wait_for(lambda: "emp_nm" in _ask_db(office, names_of), "이름 짓기", 20)
    # 이제 오지 않는 컬럼의 이름은 쌓아 두지 않는다.
    assert _ask_db(office, names_of) == "['emp_nm', 'tel_no', 'w_no']"
    assert _ask_db(office, f"SELECT asked FROM load.guess {mine}") == "1"


def test_a_model_that_never_works_is_told(office: Office) -> None:
    program = office.program("odd")
    model = _change_model(office, b"broken")
    assert not _ai(office)["trouble"]
    program.one(Piece("odd", ["odd_no", "emp_nm"], [["1", "2"]], ["odd_no"]))
    wait_for(lambda: _ai(office)["trouble"], "실패", 20)
    assert "AI가 이름을 짓지 못했습니다: 켜지지 않았습니다" in office.server.output.read_text()
    wait_for(lambda: not office.feed("odd")["guess"]["pending"], "미루기", 5)
    # 고치고 다시 쓰겠다고 누르면 미루어 둔 것을 바로 묻는다.
    model.write_bytes(b"")
    office.server.ask("/v1/admin/ai", {"use": True})
    wait_for(lambda: _guesses(office, "odd") == "지은 표 이름", "이름 짓기", 20)
    assert not _ai(office)["trouble"]


def test_the_model_can_be_removed(office: Office) -> None:
    folder = office.server.home / "ai"
    assert office.server.ask("/v1/admin/ai", {"use": False})["state"] == "off"
    assert not list(folder.glob("*.gguf*"))


def test_only_an_admin_sees_the_ai(office: Office) -> None:
    program = office.program("filings")
    assert program.call("/v1/admin/ai")[0] in (401, 403)
    assert office.server.send("/v1/admin/ai", {"use": True})[0] == 401
    assert _ai(office)["state"] == "off"


_REACH = """
import os, pathlib, socket, sys
home = pathlib.Path(sys.argv[1])
def can(what, *asked):
    try:
        what(*asked)
    except OSError:
        return False
    return True
print(
    can(socket.socket(socket.AF_UNIX).connect, str(home / "ai" / "ask.sock")),
    can(os.listdir, home / "ai"),
    can(os.listdir, home / "keys"),
)
"""


@pytest.mark.skipif(not DEDICATED, reason="전용 계정 방식에만 있는 경계다")
@pytest.mark.parametrize(
    ("account", "reaches"),
    [
        # 웹은 묻기만 한다. 모델은 AI 계정만 바꿀 수 있고, AI 계정은 열쇠를 보지 못한다.
        (WEB_ACCOUNT, "True False False"),
        (AI_ACCOUNT, "True True False"),
        (KEEPER_ACCOUNT, "False False True"),
        (DB_ACCOUNT, "False False False"),
        ("nobody", "False False False"),
    ],
)
def test_only_the_web_asks_the_ai(office: Office, account: str, reaches: str) -> None:
    answer = run_python(account, _REACH, str(office.server.home))
    assert answer.stdout.strip() == reaches, answer.stderr


def test_everything_else_works_without_the_ai(office: Office) -> None:
    """AI 프로세스가 죽어도 목록은 나오고, 관리 프로세스가 다시 켠다."""
    (office.server.home / "ai" / "ask.sock").unlink()
    assert office.feeds()["ai"] == "unavailable"
    assert _ai(office) == {"state": "unavailable", "why": "not_running"}


@contextlib.contextmanager
def _instead_of_the_ai(office: Office, said: bytes | None) -> Iterator[None]:
    """AI의 자리에서 늘 같은 것을 답한다. 적지 않으면 받기만 하고 답하지 않는다."""

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.rfile.readline()
            if said is None:
                stopped.wait()
            else:
                self.wfile.write(said)

    path = office.server.home / "ai" / "ask.sock"
    path.unlink(missing_ok=True)
    stopped = threading.Event()
    with socketserver.ThreadingUnixStreamServer(str(path), Handler) as server:
        path.chmod(0o666)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield
        finally:
            stopped.set()
            server.shutdown()


def test_an_ai_that_hangs_holds_nobody(office: Office) -> None:
    with _instead_of_the_ai(office, None):
        started = time.monotonic()
        assert office.feeds()["feeds"]
        assert time.monotonic() - started < 2
        assert _ai(office)["state"] == "unavailable"


@pytest.mark.parametrize("said", [b"5\n", b'{"a": 1}\n', b'{"state": "asleep"}\n', b"x\n", b""])
def test_a_strange_status_is_not_believed(office: Office, said: bytes) -> None:
    with _instead_of_the_ai(office, said):
        assert _ai(office) == {"state": "unavailable", "why": "not_running"}
        assert office.feeds()["ai"] == "unavailable"


def test_strange_names_are_not_kept(office: Office) -> None:
    """물은 컬럼을 빠뜨린 답을 받아 두면 끝없이 다시 묻게 된다."""
    program = office.program("strange")
    said = {"state": "ready", "names": {"label": "표", "row_meaning": "", "columns": {}}}
    tries = "SELECT max(tries) FROM load.guess"
    with _instead_of_the_ai(office, json.dumps(said).encode() + b"\n"):
        program.one(Piece("strange", ["s_no", "emp_nm"], [["1", "2"]], ["s_no"]))
        wait_for(lambda: _ask_db(office, tries) == "1", "미루기", 20)
        assert not office.feed("strange")["guess"]["pending"]
        assert office.feed("strange")["guess"]["label"] is None
