"""프로그램이 토큰으로 자료를 넣는다."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import itertools
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, cast

import pytest

from automaticdb.postgres import ACCESS_ROLE, LOADER_ROLE
from automaticdb.web.pieces import while_awake
from tests.conftest import KEEPER, WEB, Server, as_account
from tests.feeding import Office, Piece, Program, hours_from_now, moment
from tests.loading import Load

KEYS = ("no", "corp")
COLUMNS = ("no", "corp", "title")
#: 지어낸 주민등록번호.
NUMBER = "900101-1234567"
_names = itertools.count(1)


@pytest.fixture(scope="module")
def office(new_server: Callable[[], Server]) -> Office:
    return Office(new_server())


@pytest.fixture
def name() -> str:
    """시험마다 다른 자료."""
    return f"feed_{next(_names)}"


@pytest.fixture
def program(office: Office, name: str) -> Program:
    return office.program(name)


def rows_of(office: Office, name: str) -> list[list[Any]]:
    return office.server.rows(table=name, select=list(COLUMNS), order_by=[{"column": "no"}])


def report_of(answer: dict[str, Any], *names: str) -> tuple[Any, ...]:
    assert answer["state"] == "loaded", answer
    return tuple(answer["report"][one] for one in names)


def ask_db(office: Office, question: str) -> str:
    """넣는 일을 맡은 DB 계정으로 바로 묻는다."""
    answer = as_account(office.server, WEB, LOADER_ROLE, question)
    assert answer.returncode == 0, answer.stderr
    return answer.stdout.strip()


@contextmanager
def held(office: Office, table: str, until: str) -> Iterator[None]:
    """다른 일이 표를 쓰고 있는 동안. `until`이 참이 되면 놓는다."""
    hold = f"""
        DO $$ BEGIN
            LOCK TABLE business.{table} IN SHARE MODE;
            WHILE NOT ({until}) LOOP PERFORM pg_sleep(0.05); END LOOP;
        END $$
    """
    worker = threading.Thread(target=ask_db, args=(office, hold))
    worker.start()
    wait_for_lock(office, table, granted=True)
    yield
    worker.join()


def wait_for_lock(office: Office, table: str, *, granted: bool) -> None:
    look = (
        f"SELECT count(*) FROM pg_locks WHERE relation = 'business.{table}'::regclass"
        f" AND mode LIKE 'Share%' AND granted = {granted}"
    )
    deadline = time.monotonic() + 20
    while ask_db(office, look) == "0":
        assert time.monotonic() < deadline


# 토큰


def test_a_load_token_can_neither_read_nor_change(office: Office, program: Program) -> None:
    for path, body in (
        ("/v1/tables", None),
        ("/v1/query", {"table": "x"}),
        ("/v1/loads", None),
        ("/v1/feeds", None),
        ("/v1/admin/tokens", None),
        ("/v1/changes", {"action": "table.restore", "table": "x"}),
    ):
        status, answer = program.call(path, body)
        assert (status, answer["error"]["code"]) == (403, "out_of_scope"), path


def test_only_a_load_token_can_send(office: Office, name: str) -> None:
    piece = Piece(name, COLUMNS, [])
    status, answer = office.server.call("/v1/batches/pieces", piece.body)
    assert (status, answer["error"]["code"]) == (403, "out_of_scope")
    status, answer = office.issue(abilities=["data:read"], all_tables=True)
    reader = Program(office.server, {"Authorization": f"Bearer {answer['data']['token']}"})
    status, answer = reader.call("/v1/batches/pieces", piece.body)
    assert (status, answer["error"]["code"]) == (403, "out_of_scope")


@pytest.mark.parametrize(
    "change",
    [
        {"tables": []},
        {"tables": ["Upper"]},
        {"tables": ["x", "x"]},
        {"tables": [], "all_tables": True},
        {"abilities": ["data:read", "data:load"]},
    ],
)
def test_a_load_token_names_its_tables(office: Office, change: dict[str, Any]) -> None:
    status, answer = office.issue("x", **change)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


def test_a_token_sends_only_to_the_names_it_was_issued_for(office: Office, name: str) -> None:
    program = office.program(name)
    answer = program.one(Piece("other", COLUMNS, []))
    assert answer["error"]["code"] == "out_of_scope"
    assert answer["error"]["where"] == "tables[0].target_table"


def test_a_token_that_ends_soon_says_so(office: Office, name: str) -> None:
    program = office.program(name, days=7)
    status, answer = program.call("/v1/batches/pieces", Piece(name, COLUMNS, []).body)
    assert (status, [note["code"] for note in answer["notes"]]) == (200, ["token_expiring"])


def test_an_unused_load_token_keeps_working(office: Office, name: str, program: Program) -> None:
    program.one(Piece(name, COLUMNS, []))
    aged = as_account(
        office.server,
        KEEPER,
        ACCESS_ROLE,
        "UPDATE access.token_use SET last_used_at = now() - interval '200 days'",
    )
    if aged.returncode:
        aged = as_account(
            office.server,
            WEB,
            "web_state",
            "UPDATE access.token_use SET last_used_at = now() - interval '200 days'",
        )
    assert aged.returncode == 0, aged.stderr
    assert program.one(Piece(name, COLUMNS, []))["state"] == "loaded"


# 처음 온 자료와 모양이 바뀐 자료


def test_the_first_piece_waits_until_a_person_confirms_its_shape(
    office: Office, program: Program, name: str
) -> None:
    piece = Piece(name, COLUMNS, [("1", "A", "첫 글"), ("2", "A", ""), ("3", "B", None)], KEYS)
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["new_table"])
    assert (answer["batch_id"], answer["report"]) == (None, None)
    assert office.server.call(f"/v1/tables/{name}")[0] == 404
    office.confirm(name)
    answer = program.one(piece)
    assert report_of(answer, "added", "rejected", "missing_columns") == (3, {}, [])
    assert rows_of(office, name) == [["1", "A", "첫 글"], ["2", "A", None], ["3", "B", None]]
    # 번호가 같은 조각은 한 번만 들어간다.
    assert program.one(piece) == answer


def test_new_columns_wait_but_missing_ones_do_not(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    answer = program.one(Piece(name, KEYS, [("2", "A")], KEYS))
    assert report_of(answer, "added", "missing_columns") == (1, ["title"])

    wide = Piece(name, (*COLUMNS, "extra", "junk"), [("3", "A", "y", "z", "w")], KEYS)
    answer = program.one(wide)
    assert (answer["reasons"], answer["columns"]) == (["new_columns"], ["extra", "junk"])
    feed = office.feed(name)
    assert [c["name"] for c in feed["proposal"]["columns"]] == [*COLUMNS, "extra", "junk"]
    # 앞의 모양으로 온 것은 그대로 들어가고, 물어 둔 것도 남는다.
    other = Piece(name, COLUMNS, [("4", "A", "x")], KEYS, slice="b")
    assert program.one(other)["state"] == "loaded"
    assert office.feed(name)["proposal"] is not None
    office.confirm(
        name,
        {
            "table": name,
            "add": [{"name": "extra", "label": "더한 것", "type": "text", "sensitivity": "L0"}],
            "mode": "upsert",
            "columns": [
                *({"name": c, "column": c} for c in (*COLUMNS, "extra")),
                {"name": "junk", "column": None},
            ],
        },
    )
    assert program.one(wide)["state"] == "loaded"
    assert office.feed(name)["proposal"] is None
    assert office.server.rows(
        table=name, select=["no", "extra"], where=[{"column": "no", "op": "eq", "value": "3"}]
    ) == [["3", "z"]]


def test_columns_of_several_pieces_are_asked_at_once(
    office: Office, program: Program, name: str
) -> None:
    program.send(
        Piece(name, ("no", "a"), [("1", "x")], ("no",)),
        Piece(name, ("no", "b"), [("2", "y")], ("no",)),
    )
    assert [c["name"] for c in office.feed(name)["proposal"]["columns"]] == ["no", "a", "b"]


def test_new_datasets_are_confirmed_together_or_not_at_all(office: Office, name: str) -> None:
    names = [f"{name}_{one}" for one in "abc"]
    program = office.program(*names)
    pieces = [Piece(one, COLUMNS, [("1", "A", "x")], KEYS) for one in names]
    assert [a["reasons"] for a in program.send(*pieces)] == [["new_table"]] * 3
    plans = {one: office.plan(one) for one in names}
    first, last = plans[names[0]], plans[names[2]]

    # 마지막 것이 안 되면 앞의 표도 만들지 않고, 어느 것 때문인지 알린다.
    taken = {**last, "table": names[0], "new_table": {**last["new_table"], "name": names[0]}}
    status, answer = office.settle(**{**plans, names[2]: taken})
    assert (status, answer["error"]["where"]) == (409, "feeds[2]")
    unread = {**last, "mode": "append", "group_by": ["no"]}
    status, answer = office.settle(**{**plans, names[2]: unread})
    assert (status, answer["error"]["where"]) == (400, "feeds[2].plan")
    twice = office.choice(names[0], first)
    assert office.server.call("/v1/feeds/confirm", {"feeds": [twice, twice]})[0] == 400
    assert [office.server.call(f"/v1/tables/{one}")[0] for one in names] == [404] * 3
    assert [office.feed(one)["table"] for one in names] == [None] * 3

    status, answer = office.settle(**plans)
    assert (status, len(answer["data"]["tables"])) == (200, 3)
    assert [a["state"] for a in program.send(*pieces)] == ["loaded"] * 3


def test_a_choice_made_on_an_old_list_is_refused(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    plan = {
        "table": name,
        "mode": "upsert",
        "columns": [{"name": one, "column": one} for one in COLUMNS],
    }
    old = office.choice(name, {**plan, "mode": "append"})
    office.confirm(name, plan)
    status, answer = office.server.call("/v1/feeds/confirm", {"feeds": [old]})
    assert (status, answer["error"]["where"]) == (409, "feeds[0]")
    assert "저장 설정이 바뀌었습니다" in answer["error"]["message"]
    assert office.feed(name)["mode"] == "upsert"


def test_datasets_of_one_table_cannot_answer_differently_about_numbers(
    office: Office, name: str
) -> None:
    others = [f"{name}_{one}" for one in "ab"]
    program = office.program(name)
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    subject = {"action": "table.subject", "table": name, "subject": {"answer": "no_column"}}
    office.server.ask("/v1/changes", subject)
    program.send(*(Piece(one, COLUMNS, [("2", "A", NUMBER)], KEYS, target=name) for one in others))

    def plan(answer: str) -> dict[str, Any]:
        columns = [{"name": one, "column": one} for one in COLUMNS]
        return {
            "table": name,
            "mode": "upsert",
            "columns": [*columns[:2], {**columns[2], "replacement": answer}],
        }

    status, answer = office.settle(**dict(zip(others, (plan("inside"), plan("keep")), strict=True)))
    assert (status, answer["error"]["where"]) == (409, "feeds[1]")
    assert "이미 다르게 설정되어 있습니다" in answer["error"]["message"]
    columns = office.server.ask(f"/v1/tables/{name}")["columns"]
    assert [one["replacement"] for one in columns] == [None] * 3
    same = dict.fromkeys(others, plan("inside"))
    assert office.settle(**same)[0] == 200


def test_as_many_as_can_wait_are_confirmed_at_once(new_server: Callable[[], Server]) -> None:
    office = Office(new_server())
    names = [f"kind_{n}" for n in range(200)]
    programs = [office.program(*names[start : start + 100]) for start in (0, 100)]
    pieces = [Piece(one, COLUMNS, [("1", "A", "x")], KEYS, "replace") for one in names]
    for program, some in zip(programs, (pieces[:100], pieces[100:]), strict=True):
        assert [a["reasons"] for a in program.send(*some)] == [["new_table"]] * 100
    shape = office.plan(names[0])
    choices = [
        {
            "feed_id": feed["feed_id"],
            "confirmed_at": None,
            "proposed_at": feed["proposed_at"],
            "described_at": None,
            "plan": {
                **shape,
                "table": feed["target"],
                "new_table": {**shape["new_table"], "name": feed["target"]},
            },
        }
        for feed in office.feeds()["feeds"]
    ]
    made = office.server.ask("/v1/feeds/confirm", {"feeds": choices})
    assert len(set(made["tables"])) == 200
    assert {feed["proposal"] is None for feed in office.feeds()["feeds"]} == {True}
    assert programs[1].one(pieces[-1])["state"] == "loaded"


def test_what_was_answered_while_rows_were_read_is_not_asked_again(
    office: Office, program: Program, name: str
) -> None:
    piece = Piece(name, COLUMNS, [("1", "A", "x")], KEYS)
    program.one(piece)
    # 확정하는 트랜잭션이 끝나기 전에 조각을 읽고, 물을 것을 적으려고 기다리게 한다.
    confirm = f"""
        DO $$ BEGIN
            UPDATE load.feed SET confirmed_at = now(), proposal = NULL WHERE dataset = '{name}';
            PERFORM pg_advisory_xact_lock(1);
            WHILE NOT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted
                              AND transactionid = pg_current_xact_id()::xid)
            LOOP PERFORM pg_sleep(0.05); END LOOP;
        END $$
    """
    done = []
    person = threading.Thread(
        target=lambda: done.append(as_account(office.server, KEEPER, "schema_writer", confirm))
    )
    person.start()
    deadline = time.monotonic() + 20
    while ask_db(office, "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'") == "0":
        assert time.monotonic() < deadline
    answer = program.one(piece)
    person.join()
    assert done[0].returncode == 0, done[0].stderr
    assert answer["error"]["retry"] == "later"
    assert office.feed(name)["proposal"] is None


def test_a_long_look_at_the_rows_keeps_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []

    class Connection:
        async def execute(self, statement: str) -> None:
            said.append(statement)

    def work(answer: str) -> str:
        time.sleep(0.2)
        return answer

    monkeypatch.setattr("automaticdb.web.pieces._KEEP_AWAKE", 0.01)
    assert asyncio.run(while_awake(cast(Any, Connection()), work, "끝")) == "끝"
    assert len(said) > 1


def test_numbers_are_asked_together_with_the_first_shape(
    office: Office, program: Program, name: str
) -> None:
    # 답에는 싣지 않고, 확정하는 화면에서만 묻는다.
    first = Piece(name, COLUMNS, [("1", "A", "x"), ("2", "A", NUMBER)], KEYS)
    answer = program.one(first)
    assert (answer["reasons"], answer["columns"]) == (["new_table"], [])
    assert office.feed(name)["proposal"]["numbers"] == ["title"]
    # 뒤의 조각에서 나온 것과 함께 묻는다.
    program.one(Piece(name, ("no", "corp", "memo"), [("3", "A", f"담당 {NUMBER}")], KEYS))
    program.one(Piece(name, COLUMNS, [("4", "A", "x")], KEYS))
    assert office.feed(name)["proposal"]["numbers"] == ["title", "memo"]
    # 행이 틀렸으면 지금 알린다.
    short = Piece(name, COLUMNS, [("5", "A")], KEYS)
    assert program.one(short)["error"]["where"] == "rows"

    plan = office.plan(name)
    plan["columns"][3]["column"] = None
    title, _ = plan["new_table"]["columns"][2:]
    plan["new_table"]["columns"][2:] = [{**title, "replacement": "keep"}]
    office.confirm(name, plan)
    assert program.one(first)["state"] == "loaded"
    # 한 줄에 담긴 것은 적지 않아도 된다.
    assert office.server.ask(f"/v1/tables/{name}")["row_meaning"] == ""

    # 답한 컬럼과 넣지 않기로 한 컬럼은 다시 묻지 않는다.
    wide = ("no", "corp", "title", "memo", "note", "other")
    rows = [("6", "A", NUMBER, NUMBER, NUMBER, "x")]
    assert program.one(Piece(name, wide, rows, KEYS))["columns"] == ["note", "other"]
    assert office.feed(name)["proposal"]["numbers"] == ["note"]


def test_what_is_known_is_filled_in_before_a_person_looks(office: Office, name: str) -> None:
    other = f"{name}_b"
    program = office.program(name, other)
    # 다른 시험이 정한 것과 섞이지 않게, 여기에만 있는 이름으로 보낸다.
    rows = [(str(n), "A", str(9999990 + n)) for n in range(30)]
    types = {"firm": {"source_column": "회사"}}
    program.one(Piece(name, ("row", "firm", "sum"), rows, ("row", "firm"), types=types))

    # 키는 숫자처럼 생겨도 글자로 둔다. 훑어본 값은 어디에도 남기지 않는다.
    names = office.filled(name, "label", "type")
    assert names == [[None, "text"], ["회사", "text"], [None, "bigint"]]
    assert "99999" not in json.dumps(office.feed(name))

    # 누구의 정보인지 묻지 않는다. 사람이 고치지 않은 등급은 사람이 본 것으로 적지 않는다.
    plan = office.plan(name)
    del plan["new_table"]["subject"]
    for column, judge, level in zip(
        plan["new_table"]["columns"], ("person", "sender", "rule"), ("L0", "L2", None), strict=True
    ):
        column |= {"sensitivity": level, "judged_by": judge}
    plan["new_table"]["columns"][2] |= {"label": "금액", "type": "bigint", "unit": "원"}
    office.confirm(name, plan)
    table = office.server.ask(f"/v1/tables/{name}")
    assert table["subject"] == "no_column"
    levels = [(c["sensitivity"], c["sensitivity_status"]) for c in table["columns"]]
    assert levels == [("L0", "confirmed"), ("L2", "detected"), ("L0", "not_found")]

    # 같은 프로그램이 같은 이름으로 보낸 컬럼은 앞서 정한 것을 따른다. 값이 들어갈 때만이다.
    program.one(Piece(other, ("firm", "sum"), [("A", "5")], ("firm",)))
    assert office.filled(other, "label", "type", "unit", "sensitivity") == [
        ["회사", "text", None, "L2"],
        ["금액", "bigint", "원", "L0"],
    ]
    program.one(Piece(other, ("firm", "sum"), [("A", "없음")], ("firm",)))
    assert office.filled(other, "type") == [["text"], ["text"]]


def test_protection_is_proposed_again_after_the_table_is_gone(office: Office, name: str) -> None:
    program = office.program(name)
    rows = [(str(n), f"110-222-{33000 + n}", "010-0000-0000") for n in range(30)]
    types = {f"{name}_no": {"source_column": "계좌번호"}, f"{name}_who": {"sensitivity": "L1"}}
    piece = Piece(name, ("row", f"{name}_no", f"{name}_who"), rows, ("row",), types=types)
    program.one(piece)
    first = office.filled(name, "replacement", "sensitivity")
    assert first == [[None, "L0"], ["account", "L3"], [None, "L2"]]
    office.confirm(name)

    # 숨긴 표와 지운 표에 넣던 자료는 처음 온 것과 같다.
    assert office.server.change(office.device, action="schema.hide", table=name)[0] == 200
    assert program.one(piece)["reasons"] == ["table_not_available"]
    assert office.filled(name, "replacement", "sensitivity") == first
    old = f"UPDATE catalog.table_entry SET hidden_at = '2026-01-01' WHERE name = '{name}'"
    assert as_account(office.server, KEEPER, "schema_writer", old).returncode == 0
    assert office.server.change(office.device, action="schema.drop", table=name)[0] == 200
    assert program.one(piece)["reasons"] == ["new_table"]
    assert office.feed(name)["table"] is None
    assert office.filled(name, "replacement", "sensitivity") == first


def test_an_answer_to_an_older_question_is_refused(office: Office, name: str) -> None:
    program = office.program(name)
    program.one(Piece(name, ("row", "sum"), [(str(n), str(n)) for n in range(30)], ("row",)))
    looked = office.choice(name, office.plan(name))
    # 같은 것이 다시 오면 묻는 것도 그대로다.
    program.one(Piece(name, ("row", "sum"), [(str(n), str(n)) for n in range(30)], ("row",)))
    assert office.feed(name)["proposed_at"] == looked["proposed_at"]
    program.one(Piece(name, ("row", "sum"), [("1", "없음")], ("row",)))
    status, answer = office.server.call("/v1/feeds/confirm", {"feeds": [looked]})
    assert (status, answer["error"]["where"]) == (409, "feeds[0].proposed_at")
    assert office.feed(name)["table"] is None
    office.confirm(name)


def test_what_was_not_looked_at_is_not_called_seen(office: Office, name: str) -> None:
    program = office.program(name)
    columns = (f"{name}_row", f"{name}_sum")
    big = Piece(name, columns, [(str(n), "없음") for n in range(40)], columns[:1])
    # 나눠 올리는 조각은 행이 오기 전에 묻는다.
    assert open_split(program, big)["state"] == "waiting"
    program.one(Piece(name, columns, [(str(n), str(n)) for n in range(30)], columns[:1]))
    assert office.filled(name, "type", "sensitivity") == [["text", None], ["text", None]]


def test_what_was_said_once_is_kept(office: Office, name: str) -> None:
    program = office.program(name, f"{name}_b")
    who = f"{name}_who"
    marked = {who: {"sensitivity": "L0", "pii_types": ["name"]}}
    piece = Piece(name, ("row", who), [("1", "가")], ("row",), types=marked)
    program.one(piece)
    assert office.filled(name, "sensitivity")[1] == ["L2"]
    program.one(Piece(name, piece.columns, piece.rows, ("row",)))
    assert office.filled(name, "sensitivity")[1] == ["L2"]
    assert office.feed(name)["proposal"]["columns"][1]["pii_types"] == ["name"]

    # 숨긴 컬럼에 정해 둔 보호도 따른다.
    plan = office.plan(name)
    del plan["new_table"]["subject"]
    plan["new_table"]["columns"][1] |= {"sensitivity": "L3", "replacement": "other"}
    office.confirm(name, plan)
    hide = {"action": "schema.hide", "table": name, "column": who}
    assert office.server.change(office.device, **hide)[0] == 200
    program.one(Piece(f"{name}_b", piece.columns, piece.rows, ("row",)))
    assert office.filled(f"{name}_b", "replacement", "sensitivity")[1] == ["other", "L3"]


def test_what_the_program_describes_is_filled_in(office: Office, name: str) -> None:
    program = office.program(name)
    # 다른 시험이 정한 것과 섞이지 않게, 여기에만 있는 이름으로 보낸다.
    no, corp_no, who = columns = tuple(f"{name}_{one}" for one in ("no", "corp", "who"))
    corp = {"name": corp_no, "label": "법인등록번호", "replacement": "keep", "reason": "회사 번호"}
    told = {
        "dataset": name,
        "label": "기업 개황",
        "row_meaning": "회사 하나",
        "columns": [
            {"name": no, "label": "고유번호", "sensitivity": "L0"},
            corp,
            {"name": who, "label": "대표자", "type": "varchar(20)", "sensitivity": "L2"},
        ],
    }
    status, answer = program.describe(told)
    assert (status, answer["data"]) == (200, {"described": 1})
    # 설명만으로는 물을 것도, 표도 생기지 않는다.
    assert name not in {feed["dataset"] for feed in office.feeds()["feeds"]}
    assert office.server.call(f"/v1/tables/{name}")[0] == 404

    piece = Piece(name, columns, [("1", "9001011234567", "가")], columns[:1])
    program.one(piece)

    def filled(*what: str) -> list[list[Any]]:
        return office.filled(name, *what)

    feed = office.feed(name)
    assert feed["described"] == {
        "label": "기업 개황",
        "row_meaning": "회사 하나",
        "reasons": {corp_no: "회사 번호"},
    }
    # 까닭이 있어도 번호의 모양이 나온 컬럼은 사람이 답한다.
    assert feed["proposal"]["numbers"] == [corp_no]
    assert filled("label", "type", "sensitivity", "replacement") == [
        ["고유번호", "text", "L0", None],
        ["법인등록번호", "text", "L0", None],
        ["대표자", "text", "L2", None],
    ]
    # 다시 알리면 바뀌고, 사람이 정한 표는 뒤에 바뀌어도 그대로다.
    looked = office.choice(name, office.plan(name))
    program.describe({**told, "columns": [{**corp, "label": "법인 번호"}]})
    assert filled("label") == [[None], ["법인 번호"], [None]]
    # 설명이 바뀌기 전에 본 것으로는 정할 수 없다.
    status, answer = office.server.call("/v1/feeds/confirm", {"feeds": [looked]})
    assert (status, answer["error"]["where"]) == (409, "feeds[0].described_at")
    office.confirm(name)
    program.describe({**told, "label": "바뀐 이름"})
    assert office.server.ask(f"/v1/tables/{name}")["label"] == name
    # 정한 뒤에 새 컬럼이 오면 그때의 설명으로 채운다.
    program.describe({**told, "columns": [corp, {"name": "extra", "label": "더한 것"}]})
    wider = Piece(name, (*columns, "extra"), [("1", "A", "가", "x")], columns[:1])
    assert program.one(wider)["reasons"] == ["new_columns"]
    (column,) = [c for c in office.feed(name)["proposal"]["columns"] if c["name"] == "extra"]
    assert (column["filled"]["label"], column["filled"]["from"]["label"]) == ("더한 것", "sender")


def test_an_answer_to_a_corrected_description_is_refused(office: Office, name: str) -> None:
    program = office.program(name)
    corp = f"{name}_corp"
    office.start(program, Piece(name, ("no", corp), [("1", "x")], ("no",)))
    told = {"name": corp, "replacement": "keep", "reason": "회사의 번호입니다."}
    program.describe({"dataset": name, "columns": [told]})
    late = Piece(name, ("no", corp), [("2", "9001011234567")], ("no",))
    assert program.one(late)["reasons"] == ["numbers_found"]
    feed = office.feed(name)
    assert feed["described"]["reasons"] == {corp: "회사의 번호입니다."}
    columns = [
        {"name": "no", "column": "no"},
        {"name": corp, "column": corp, "replacement": "keep"},
    ]
    plan = {"table": name, "mode": feed["mode"], "group_by": [], "columns": columns}
    looked = office.choice(name, plan)
    # 이미 정한 자료라 다시 물은 것이 없어도, 본 까닭을 프로그램이 거두었으면 그 답을 쓰지 않는다.
    program.describe({"dataset": name, "columns": [{"name": corp, "replacement": "resident"}]})
    status, answer = office.server.call("/v1/feeds/confirm", {"feeds": [looked]})
    assert (status, answer["error"]["where"]) == (409, "feeds[0].described_at")
    assert program.one(late)["reasons"] == ["numbers_found"]
    # 같은 것을 다시 알린 것은 바뀐 것이 아니다.
    looked = office.choice(name, plan)
    program.describe({"dataset": name, "columns": [{"name": corp, "replacement": "resident"}]})
    assert office.server.call("/v1/feeds/confirm", {"feeds": [looked]})[0] == 200


@pytest.mark.parametrize(
    ("change", "where"),
    [
        ({"target": "someone_elses"}, "datasets[1].target"),
        ({"mode": "upsert"}, "datasets[1].mode"),
        ({"label": f"예: {NUMBER}"}, "datasets[1].label"),
        ({"row_meaning": "serviceKey=abcdefghijklmnop1234"}, "datasets[1].row_meaning"),
        ({"label": "두\n줄"}, "datasets[1].label"),
        ({"renewed": ["z"]}, "datasets[1]"),
        ({"columns": [{"name": "a"}, {"name": "a"}]}, "datasets[1]"),
        ({"columns": [{"name": "a", "type": "money"}]}, "datasets[1].columns[0].type"),
        ({"columns": [{"name": "a", NUMBER: "x"}]}, "datasets[1].columns[0]"),
        ({"columns": [{"name": "a", "replacement": "keep"}]}, "datasets[1].columns[0]"),
        ({"columns": [{"name": "a", "reason": "금액"}]}, "datasets[1].columns[0]"),
        (
            {"columns": [{"name": "a", "replacement": "keep", "reason": f"{NUMBER}은 예"}]},
            "datasets[1].columns[0].reason",
        ),
    ],
)
def test_a_wrong_description_changes_nothing(
    office: Office, name: str, change: dict[str, Any], where: str
) -> None:
    other = f"{name}_b"
    program = office.program(name, other)
    good = {"dataset": name, "label": "좋은 것"}
    status, answer = program.describe(good, {"dataset": other, **change})
    assert status in (400, 403), answer
    assert answer["error"]["where"] == where
    # 받은 값은 돌려주지 않고, 함께 온 것도 두지 않는다.
    assert "1234" not in json.dumps(answer, ensure_ascii=False)
    kept = f"SELECT count(*) FROM load.description WHERE dataset IN ('{name}', '{other}')"
    assert ask_db(office, kept) == "0"
    program.one(Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    assert office.feed(name)["described"] == {"reasons": {}}


def test_only_a_load_token_can_describe(office: Office, name: str) -> None:
    body = {"format_version": "1", "service": "collector"}
    body |= {"datasets": [{"dataset": name, "target": name}]}  # type: ignore[dict-item]
    status, answer = office.server.call("/v1/batches/datasets", body)
    assert (status, answer["error"]["code"]) == (403, "out_of_scope")
    program = office.program(name)
    wrongs: tuple[dict[str, Any], ...] = (
        {"service": "Other"},
        {"format_version": "2"},
        {"datasets": []},
    )
    for wrong in wrongs:
        assert program.describe({"dataset": name}, **wrong)[0] == 400
    assert program.describe({"dataset": name}, {"dataset": name})[0] == 400
    status, answer = program.call("/v1/batches/datasets", b" " * (5 * 1024 * 1024 + 1))
    assert (status, answer["error"]["code"]) == (413, "too_large")


def test_descriptions_do_not_pile_up(new_server: Callable[[], Server]) -> None:
    office = Office(new_server())
    program = office.program("x")

    def described(start: int, count: int) -> list[dict[str, Any]]:
        return [{"dataset": f"d_{n}", "target": "x"} for n in range(start, start + count)]

    # 토큰 하나로는 모두의 자리를 채울 수 없다.
    for start in range(0, 500, 100):
        assert program.describe(*described(start, 100))[0] == 200
    status, answer = program.describe(*described(500, 1))
    assert (status, answer["error"]["where"]) == (409, "datasets")
    for start in range(500, 2000, 500):
        other = office.program("x")
        for at in range(start, start + 500, 100):
            assert other.describe(*described(at, 100))[0] == 200
    assert office.program("x").describe(*described(2000, 1))[0] == 409
    # 이미 받은 것은 바꿀 수 있다.
    assert program.describe({"dataset": "d_1", "target": "x", "label": "하나"})[0] == 200
    # 오래도록 데이터가 오지 않은 것은 지운다.
    program.one(Piece("d_1", ("a",), [("1",)], mode="append", target="x"))
    ask_db(office, "UPDATE load.description SET told_at = now() - interval '31 days'")
    kept = "SELECT string_agg(dataset, ',' ORDER BY dataset) FROM load.description"
    assert program.describe(*described(2000, 1))[0] == 200
    assert ask_db(office, kept) == "d_1,d_2000"
    # 오래된 것을 그대로 다시 알려도, 지우면서 함께 잃지 않는다.
    ask_db(office, "DELETE FROM load.description WHERE dataset = 'd_1'")
    ask_db(office, "UPDATE load.description SET told_at = now() - interval '31 days'")
    assert program.describe(*described(2000, 1))[0] == 200
    assert ask_db(office, kept) == "d_2000"


def test_the_list_tells_what_can_be_answered_there(office: Office, name: str) -> None:
    other = f"{name}_b"
    program = office.program(name)
    types = {"title": {"type": "bigint"}, "memo": {"source_column": "비고"}}
    office.start(program, Piece(name, COLUMNS, [("1", "A", "5")], KEYS, types=types))
    plain: dict[str, Any] = {
        "table": name,
        "mode": "upsert",
        "columns": [{"name": one, "column": one} for one in COLUMNS],
    }
    program.one(Piece(other, COLUMNS, [("1", "A", "5")], KEYS, target=name, types=types))
    office.confirm(other, plain)

    # 글자가 아닌 컬럼의 번호는 가릴 수 없다. 앞의 여섯 자리가 생일이 되는 지어낸 금액이다.
    number = program.one(Piece(name, COLUMNS, [("2", "A", "9001011234567")], KEYS, types=types))
    wrong = program.one(Piece(name, COLUMNS, [("3", "A", "x")], KEYS, types=types))
    assert (number["reasons"], wrong["reasons"]) == (["numbers_found"], ["too_many_wrong"])

    def waiting(answer: dict[str, Any], *what: str) -> list[Any]:
        found = office.feeds()["waiting"]
        (piece,) = [one for one in found if one["batch_id"] == answer["batch_id"]]
        return [piece[one] for one in what]

    assert waiting(number, "numbers", "not_sealable", "answered") == [["title"], ["title"], False]
    office.accept(wrong["batch_id"], "too_many_wrong", left_out=1)
    assert waiting(wrong, "accepted", "answered") == [True, True]

    # 넣을 곳을 다시 정하면, 앞의 결과를 보고 넣기로 한 것은 남지 않는다.
    answered = [*plain["columns"][:2], {**plain["columns"][2], "replacement": "keep"}]
    office.confirm(name, {**plain, "columns": answered})
    assert waiting(wrong, "accepted", "answered") == [False, True]
    assert waiting(number, "numbers", "answered") == [[], True]

    # 같은 표에 넣는 다른 자료가 먼저 더한 컬럼은 또 더할 수 없다.
    wide = (*COLUMNS, "memo")
    for one in (name, other):
        program.one(Piece(one, wide, [("4", "A", "5", "x")], KEYS, target=name, types=types))
    assert [office.feed(one)["existing"] for one in (name, other)] == [list(COLUMNS)] * 2
    memo = {"name": "memo", "label": "비고", "type": "text", "sensitivity": "L0"}
    more = [*plain["columns"], {"name": "memo", "column": "memo"}]
    office.confirm(name, {**plain, "add": [memo], "columns": more})
    assert office.feed(other)["existing"] == list(wide)


def test_the_list_tells_how_far_each_dataset_has_come(
    office: Office, program: Program, name: str
) -> None:
    run = f"{name}_run"
    pieces = [
        Piece(name, COLUMNS, [("1", "A", "x"), ("2", "A", "x")], KEYS, run_id=run),
        Piece(name, COLUMNS, [("3", NUMBER, NUMBER)], KEYS, run_id=run, piece_no=2),
    ]
    program.one(pieces[0])
    assert office.feed(name)["loaded_at"] is None
    office.confirm(name)
    assert office.feed(name)["loaded_at"] is None
    assert [a["state"] for a in program.send(*pieces)] == ["loaded", "waiting"]
    feed = office.feed(name)
    assert feed["loaded_at"] > feed["confirmed_at"]
    (found,) = [one for one in office.feeds()["runs"] if one["run_id"] == run]
    assert found["feeds"] == [feed["feed_id"]]
    assert found["bars"] == [[1, "loaded", 2], [2, "waiting", 1]]

    # 답한 컬럼은 다시 묻지 않고, 모두 답하고 나면 다시 보내기만 기다린다.
    change = {"action": "column.replacement", "table": name, "replacement": "keep"}
    for left, column in ((["corp", "title"], "corp"), (["title"], "title"), ([], None)):
        (one,) = [one for one in office.feeds()["waiting"] if one["run_id"] == run]
        assert (one["numbers"], one["answered"]) == (left, not left)
        if column:
            office.server.ask("/v1/changes", {**change, "column": column})
    assert program.one(pieces[1])["state"] == "loaded"


def test_a_missing_key_waits(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    piece = Piece(name, ("no", "title"), [("2", "x")], ("no",))
    answer = program.one(piece)
    assert (answer["reasons"], answer["columns"]) == (["missing_required"], ["corp"])
    # 다음 것이 제대로 오면 물었던 것이 사라진다.
    assert program.one(Piece(name, COLUMNS, [("2", "A", "x")], KEYS))["state"] == "loaded"
    assert office.feed(name)["proposal"] is None


def test_renaming_a_table_and_a_column_does_not_disturb_the_program(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    for change in (
        {"action": "column.rename", "table": name, "column": "title", "to": "headline"},
        {"action": "table.rename", "table": name, "to": f"{name}_now"},
    ):
        office.server.ask("/v1/changes", change)
    assert program.one(Piece(name, COLUMNS, [("1", "A", "y")], KEYS))["report"]["changed"] == 1
    assert office.server.rows(table=f"{name}_now", select=["headline"]) == [["y"]]


def test_a_hidden_table_waits_until_it_is_back(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    change = {"action": "schema.hide", "table": name}
    assert office.server.change(office.device, **change)[0] == 200
    piece = Piece(name, COLUMNS, [("2", "A", "x")], KEYS)
    assert program.one(piece)["reasons"] == ["table_not_available"]
    office.server.ask("/v1/changes", {"action": "table.restore", "table": name})
    assert program.one(piece)["state"] == "loaded"


def test_pieces_can_go_into_a_table_made_from_a_file(
    office: Office, program: Program, name: str
) -> None:
    text = "no,corp,title\n1,A,파일\n2,A,파일\n"
    late, new = hours_from_now(-1), hours_from_now(1)
    keys = {"no": {"is_key": True, "type": "text"}, "corp": {"is_key": True, "type": "text"}}
    Load(office.server, text, name, new=keys).run()
    columns, keys_now = ("id", "corp", "title"), ("id", "corp")
    rows = [("1", "A", "프로그램")]
    piece = Piece(name, columns, rows, keys_now, collected_at=new)
    assert program.one(piece)["reasons"] == ["new_table"]
    plan = {
        "table": name,
        "mode": "upsert",
        "columns": [
            {"name": "id", "column": "no"},
            {"name": "corp", "column": "corp"},
            {"name": "title", "column": "title"},
        ],
    }
    for bad, code in (
        ({**plan, "columns": plan["columns"][:1]}, "conflict"),
        ({**plan, "mode": "replace"}, "invalid_request"),
        ({**plan, "table": "nope"}, "invalid_request"),
        (
            {**plan, "columns": [{"name": "id", "column": "nope"}, *plan["columns"][1:]]},
            "column_not_available",
        ),
    ):
        _, answer = office.settle(**{name: bad})
        assert answer["error"]["code"] == code, answer
    office.confirm(name, plan)
    # 파일을 넣기 전에 수집한 것은 파일의 행을 덮지 않는다.
    old = Piece(name, columns, [*rows, ("3", "A", "옛것")], keys_now, collected_at=late)
    assert report_of(program.one(old), "added", "changed", "kept_newer") == (1, 0, 1)
    assert report_of(program.one(piece), "added", "changed") == (0, 1)
    assert rows_of(office, name) == [
        ["1", "A", "프로그램"],
        ["2", "A", "파일"],
        ["3", "A", "옛것"],
    ]


def test_a_table_without_keys_cannot_be_overwritten_by_row(
    office: Office, program: Program, name: str
) -> None:
    program.one(Piece(name, ("a",), [("1",)]))
    status, answer = office.settle(**{name: office.plan(name, mode="upsert")})
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert office.server.call(f"/v1/tables/{name}")[0] == 404


def test_a_hidden_column_comes_back_with_its_place(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    hide = {"action": "schema.hide", "table": name, "column": "title"}
    assert office.server.change(office.device, **hide)[0] == 200
    wide = Piece(name, (*COLUMNS, "junk"), [("2", "A", "y", "z")], KEYS)
    assert program.one(wide)["reasons"] == ["new_columns"]
    feed = office.feed(name)
    assert (feed["columns"]["title"], feed["hidden"]) == (None, ["title"])
    chosen = {**feed["columns"], "junk": None}
    office.confirm(
        name,
        {
            "table": name,
            "mode": "upsert",
            "columns": [{"name": one, "column": column} for one, column in chosen.items()],
        },
    )
    change = {"action": "column.restore", "table": name, "column": "title"}
    office.server.ask("/v1/changes", change)
    assert program.one(wide)["state"] == "loaded"
    assert rows_of(office, name) == [["1", "A", "x"], ["2", "A", "y"]]


def test_only_columns_that_are_not_wanted_wait(office: Office, program: Program, name: str) -> None:
    first = Piece(name, ("a", "junk"), [("1", "j")], mode="append")
    program.one(first)
    plan = office.plan(name)
    plan["new_table"]["columns"] = plan["new_table"]["columns"][:1]
    plan["columns"][1]["column"] = None
    office.confirm(name, plan)
    assert program.one(first)["state"] == "loaded"
    answer = program.one(Piece(name, ("junk",), [("j",)], mode="append"))
    assert (answer["reasons"], answer["columns"]) == (["missing_required"], ["a"])


def test_what_was_asked_can_be_cleared_away(office: Office, program: Program, name: str) -> None:
    piece = Piece(name, COLUMNS, [("1", "A", "x")], KEYS)
    program.one(piece)
    path = f"/v1/feeds/{office.feed(name)['feed_id']}/dismiss"
    office.server.ask(path, b"")
    assert office.feed(name)["proposal"] is None
    assert office.server.call(path, b"")[0] == 409
    assert program.one(piece)["reasons"] == ["new_table"]
    assert office.feed(name)["proposal"] is not None


def test_too_many_unsettled_datasets_are_turned_away(new_server: Callable[[], Server]) -> None:
    office = Office(new_server())
    program = office.program("x")

    def piece(n: int, rows: list[tuple[str]]) -> Piece:
        return Piece(f"many_{n}", ("a",), rows, mode="append", target="x")

    # 행이 없는 것은 볼 것이 없으니 적지도, 세지도 않는다.
    for answer in program.send(*(piece(n, []) for n in range(100))):
        assert (answer["state"], answer["batch_id"]) == ("loaded", None)
    assert office.feeds()["feeds"] == []
    for start in (0, 100):
        answers = program.send(*(piece(start + n, [("1",)]) for n in range(100)))
        assert {answer["state"] for answer in answers} == {"waiting"}
    answer = program.one(piece(200, [("1",)]))
    assert (answer["error"]["code"], answer["error"]["where"]) == ("conflict", "source.dataset")
    office.server.ask(f"/v1/feeds/{office.feed('many_7')['feed_id']}/dismiss", b"")
    assert program.one(piece(200, [("1",)]))["state"] == "waiting"


def test_settling_a_dataset_again_while_a_piece_is_checked(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    other = f"{name}_other"
    office.start(office.program(other), Piece(other, COLUMNS, [("0", "A", "x")], KEYS))
    piece = Piece(name, COLUMNS, [("2", "A", "x")], KEYS)
    answers: list[dict[str, Any]] = []
    moved = f"""EXISTS (SELECT 1 FROM load.feed f JOIN catalog.table_entry t USING (table_id)
                        WHERE f.dataset = '{name}' AND t.name = '{other}')"""
    with held(office, name, moved):
        sender = threading.Thread(target=lambda: answers.append(program.one(piece)))
        sender.start()
        wait_for_lock(office, name, granted=False)
        columns = [{"name": c, "column": c} for c in COLUMNS]
        office.confirm(name, {"table": other, "mode": "upsert", "columns": columns})
        sender.join()
    assert answers[0]["error"]["retry"] == "later"
    assert program.one(piece)["state"] == "loaded"
    assert [row[0] for row in rows_of(office, name)] == ["1"]
    assert [row[0] for row in rows_of(office, other)] == ["0", "2"]


# 넣기


def test_only_what_differs_changes(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x"), ("2", "A", "x")], KEYS))
    rows = [("1", "A", "x"), ("2", "A", "y"), ("3", "A", "z"), ("3", "A", "z")]
    answer = program.one(Piece(name, COLUMNS, rows, KEYS, slice="b"))
    assert report_of(answer, "added", "changed", "unchanged", "same_twice") == (1, 1, 1, 1)


def test_wrong_rows_are_counted_and_the_rest_go_in(
    office: Office, program: Program, name: str
) -> None:
    kinds = {"title": {"type": "integer"}}
    rows = [(str(n), "A", str(n)) for n in range(40)]
    office.start(program, Piece(name, COLUMNS, rows, KEYS, types=kinds))
    rows = [(str(n), "B", str(n)) for n in range(39)] + [("x", "B", "글자")]
    answer = program.one(Piece(name, COLUMNS, rows, KEYS, types=kinds))
    assert report_of(answer, "added", "rejected") == (39, {"cast_error": 1})
    found = office.server.ask(f"/v1/loads/{answer['batch_id']}")
    assert found["rejected_rows"] == [{"line": 40, "error": "cast_error", "column": "title"}]

    rows = [("1", "C", "글자"), ("2", "C", "2")]
    piece = Piece(name, COLUMNS, rows, KEYS, types=kinds)
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_wrong"])
    # 넣으면 무엇이 달라지는지는 보내는 쪽에 알리지 않는다.
    assert answer["report"] is None
    assert program.one(piece) == answer
    seen = {"stops": ["too_many_wrong"], "changed": 0, "deleted": 0, "left_out": 1}
    path = f"/v1/feeds/pieces/{answer['batch_id']}"
    assert office.server.call(f"{path}/accept", {**seen, "changed": 1})[0] == 409
    office.server.ask(f"{path}/accept", seen)
    assert report_of(program.one(piece), "added") == (1,)
    assert office.server.call(f"{path}/refuse", b"")[0] == 409


def test_a_worse_result_than_the_accepted_one_waits_again(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "1")], KEYS))
    rows = [(None if n < 2 else str(n), "B", f"글 {n}") for n in range(20)]
    piece = Piece(name, COLUMNS, rows, KEYS)
    batch_id = program.one(piece)["batch_id"]
    office.accept(batch_id, "too_many_wrong", left_out=2)
    change = {"action": "column.type", "table": name, "column": "title", "type": "bigint"}
    office.server.ask("/v1/changes", change)
    # 이제는 모든 행이 틀린다.
    assert program.one(piece)["reasons"] == ["too_many_wrong"]
    office.accept(batch_id, "too_many_wrong", left_out=20)
    assert report_of(program.one(piece), "added") == (0,)


def test_rows_the_sender_left_out_are_counted_too(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    told = {"rows_read": 10, "quarantined": {"count": 9, "by_error": {"misaligned_row": 9}}}
    piece = Piece(name, COLUMNS, [("2", "A", "x")], KEYS, table=told)
    answer = program.one(piece)
    assert answer["reasons"] == ["too_many_wrong"]
    (shown,) = [w for w in office.feeds()["waiting"] if w["batch_id"] == answer["batch_id"]]
    assert (shown["report"]["quarantined"], shown["report"]["left_out"]) == (9, 9)
    office.server.ask(f"/v1/feeds/pieces/{answer['batch_id']}/refuse", b"")
    answer = program.one(piece)
    assert (answer["state"], answer["report"]) == ("refused", None)


@pytest.mark.parametrize("known", [True, False])
def test_a_piece_whose_rows_were_all_left_out_waits(
    office: Office, program: Program, name: str, known: bool
) -> None:
    if known:
        office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    piece = Piece(name, COLUMNS, [], KEYS, table={"rows_read": 9, "quarantined": {"count": 9}})
    assert program.one(piece)["reasons"] == ["too_many_wrong"]
    answer = open_split(program, piece)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_wrong"])
    office.accept(answer["batch_id"], "too_many_wrong", left_out=9)
    assert report_of(program.one(piece), "quarantined") == (9,)


def test_a_later_row_is_not_overwritten_by_an_earlier_one(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS, collected_at=moment(1)))
    late = Piece(name, COLUMNS, [("1", "A", "새것")], KEYS, slice="b", collected_at=moment(9))
    program.one(late)
    rows = [("0", "A", "y"), ("1", "A", "옛것"), ("2", "A", "옛것")]
    early = Piece(name, COLUMNS, rows, KEYS, slice="c", collected_at=moment(5))
    assert report_of(program.one(early), "added", "changed", "kept_newer") == (1, 1, 1)
    assert rows_of(office, name) == [["0", "A", "y"], ["1", "A", "새것"], ["2", "A", "옛것"]]
    # 자료의 같은 부분이라고 적었어도, 행마다 따로 본다.
    old = Piece(name, COLUMNS, [("3", "A", "x")], KEYS, slice="c", collected_at=moment(4))
    assert report_of(program.one(old), "added") == (1,)


def test_a_value_a_later_piece_saw_is_not_overwritten(
    office: Office, program: Program, name: str
) -> None:
    def piece(minute: int, title: str) -> Piece:
        return Piece(name, COLUMNS, [("1", "A", title)], KEYS, collected_at=moment(minute))

    office.start(program, piece(1, "새것"))
    seen = program.one(piece(9, "새것"))
    assert report_of(seen, "unchanged") == (1,)
    assert report_of(program.one(piece(5, "옛것")), "changed", "kept_newer") == (0, 1)
    # 그대로라고 본 것이 뒤로 가지 않는다.
    assert report_of(program.one(piece(6, "새것")), "unchanged", "kept_newer") == (1, 0)
    assert report_of(program.one(piece(8, "옛것")), "kept_newer") == (1,)
    assert rows_of(office, name) == [["1", "A", "새것"]]
    assert report_of(program.one(piece(10, "더 새것")), "changed") == (1,)


def test_a_file_a_person_loaded_counts_as_later(
    office: Office, program: Program, name: str
) -> None:
    rows = [("1", "A", "x"), ("2", "A", "x")]
    office.start(program, Piece(name, COLUMNS, rows, KEYS, collected_at=hours_from_now(-9)))
    # 하나는 고치고 하나는 그대로 둔다.
    Load(office.server, "no,corp,title\n1,A,고침\n2,A,x\n", name, mode="upsert").run()
    old = [("1", "A", "옛것"), ("2", "A", "옛것")]
    late = Piece(name, COLUMNS, old, KEYS, collected_at=hours_from_now(-1))
    assert report_of(program.one(late), "changed", "kept_newer") == (0, 2)
    assert rows_of(office, name) == [["1", "A", "고침"], ["2", "A", "x"]]


def test_an_older_original_does_not_replace_a_later_one(
    office: Office, program: Program, name: str
) -> None:
    def piece(minute: int, number: str) -> Piece:
        return Piece(name, ("no", "title"), [("1", number)], ("no",), collected_at=moment(minute))

    first = piece(1, "900101-1234567")
    program.one(first)
    plan = office.plan(name)
    plan["new_table"]["subject"] = {"answer": "no_column"}
    plan["new_table"]["columns"][1] |= {"replacement": "resident", "sensitivity": "L3"}
    office.confirm(name, plan)
    program.one(first)
    program.one(piece(9, "910202-2345678"))
    # 가린 글은 같아도 원래 값이 다르다.
    assert report_of(program.one(piece(5, "920303-1456789")), "unchanged") == (1,)
    status, answer = office.server.change(
        office.device, action="number.reveal", table=name, column="title", rows=[["1"]]
    )
    assert (status, answer["data"]["values"]) == (200, ["910202-2345678"])


def test_an_accepted_piece_goes_in_after_the_rest_of_its_run(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS))
    at = hours_from_now(-1)
    rows = [("1", "A", "x"), (None, "A", "x")]
    first = Piece(name, COLUMNS, rows, KEYS, run_id=f"{name}_run", collected_at=at)
    second = Piece(
        name, COLUMNS, [("2", "A", "x")], KEYS, run_id=f"{name}_run", piece_no=2, collected_at=at
    )
    answers = program.send(first, second)
    assert [answer["state"] for answer in answers] == ["waiting", "loaded"]
    office.accept(answers[0]["batch_id"], "too_many_wrong", left_out=1)
    assert report_of(program.one(first), "added") == (1,)


def test_an_empty_piece_is_done_at_once(office: Office, program: Program, name: str) -> None:
    piece = Piece(name, (), [])
    answer = program.one(piece)
    assert report_of(answer, "row_count", "added") == (0, 0)
    assert answer["batch_id"] is None
    assert program.one(piece) == open_split(program, piece) | {"index": 0} == answer
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    answer = program.one(Piece(name, (), []))
    assert report_of(answer, "deleted") == (0,)
    assert answer["batch_id"] is not None
    assert len(rows_of(office, name)) == 1


def test_identity_numbers_wait_for_an_answer(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    rows = [("2", "A", "담당 900101-1234567"), ("3", "A", "x")]
    piece = Piece(name, COLUMNS, rows, KEYS)
    answer = program.one(piece)
    assert (answer["reasons"], answer["columns"]) == (["numbers_found"], ["title"])
    assert program.one(piece) == answer
    path = f"/v1/feeds/pieces/{answer['batch_id']}/accept"
    seen = {"stops": ["numbers_found"], "changed": 0, "deleted": 0, "left_out": 0}
    assert office.server.call(path, seen)[0] == 409
    subject = {"action": "table.subject", "table": name, "subject": {"answer": "no_column"}}
    office.server.ask("/v1/changes", subject)
    change = {"action": "column.replacement", "table": name, "column": "title"}
    office.server.ask("/v1/changes", {**change, "replacement": "inside"})
    assert report_of(program.one(piece), "added") == (2,)
    assert rows_of(office, name)[1] == ["2", "A", "담당 [주민등록번호]"]


def test_a_whole_run_is_rolled_back_together(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x"), ("2", "A", "x")], KEYS))
    run = "run_together"
    pieces = [
        Piece(name, COLUMNS, [("1", "A", "y")], KEYS, slice="a", run_id=run),
        Piece(name, COLUMNS, [("1", "A", "z"), ("3", "A", "z")], KEYS, "upsert", "b", run, 2),
    ]
    assert [a["state"] for a in program.send(*pieces)] == ["loaded", "loaded"]
    body = {"service": "collector", "run_id": run}
    assert office.server.ask("/v1/feeds/runs/rollback", body)["rolled_back"] == 2
    assert rows_of(office, name) == [["1", "A", "x"], ["2", "A", "x"]]
    assert [a["state"] for a in program.send(*pieces)] == ["rolled_back", "rolled_back"]
    assert office.server.call("/v1/feeds/runs/rollback", body)[0] == 409


def test_the_rest_of_a_rolled_back_run_stays_out(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS))
    run = f"{name}_run"
    rows: list[list[tuple[str | None, ...]]] = [
        [("1", "A", "x")],
        [("2", "A", "x"), (None, "A", "x")],
        [("3", "A", "x")],
        [("4", "A", "x")],
    ]
    loaded, stopped, split, unsent = (
        Piece(name, COLUMNS, some, KEYS, run_id=run, piece_no=n + 1) for n, some in enumerate(rows)
    )
    assert [a["state"] for a in program.send(loaded, stopped)] == ["loaded", "waiting"]
    batch_id = open_split(program, split)["batch_id"]
    assert send_part(program, batch_id, 1, split.lines) == 200
    body = {"service": "collector", "run_id": run}
    assert office.server.ask("/v1/feeds/runs/rollback", body)["rolled_back"] == 1
    answers = program.send(loaded, stopped, split, unsent)
    assert [a["state"] for a in answers] == ["rolled_back"] * 4
    assert [a["batch_id"] is None for a in answers] == [False, False, False, True]
    assert [a["report"] is None for a in answers] == [False, True, True, True]
    status, answer = program.call(f"/v1/batches/{batch_id}/finish", {"parts": 1})
    assert (status, answer["data"]["state"]) == (200, "rolled_back")
    assert ask_db(office, f"SELECT count(*) FROM load.part WHERE batch_id = {batch_id}") == "0"
    assert open_split(program, unsent)["state"] == "rolled_back"
    assert [row[0] for row in rows_of(office, name)] == ["0"]


def test_what_an_older_piece_left_alone_is_not_lost(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS, collected_at=moment(1)))
    run = f"{name}_run"
    wrong = [("1", "A", "틀린 값")]
    program.one(Piece(name, COLUMNS, wrong, KEYS, run_id=run, collected_at=moment(9)))
    old = Piece(name, COLUMNS, [("1", "A", "맞는 값")], KEYS, collected_at=moment(5))
    assert report_of(program.one(old), "kept_newer") == (1,)
    # 되돌리면 늦게 온 것의 행도 표에 없게 되므로, 그것부터 되돌리게 한다.
    status, answer = office.server.call(
        "/v1/feeds/runs/rollback", {"service": "collector", "run_id": run}
    )
    assert (status, answer["error"]["code"]) == (409, "conflict")


def test_a_replacing_file_is_not_undone_over_newer_rows(
    office: Office, program: Program, name: str
) -> None:
    rows = [("1", "A", "x"), ("2", "A", "x")]
    office.start(program, Piece(name, COLUMNS, rows, KEYS))
    file = Load(office.server, "no,corp,title\n1,A,x\n", name, mode="replace")
    file.run("too_many_deleted")
    again = Piece(name, COLUMNS, [("2", "A", "y")], KEYS, collected_at=hours_from_now(1))
    assert report_of(program.one(again), "added") == (1,)
    assert office.server.call(f"/v1/loads/{file.batch_id}/rollback", b"")[0] == 409
    assert rows_of(office, name) == [["1", "A", "x"], ["2", "A", "y"]]


def test_a_run_that_a_later_piece_built_on_is_not_rolled_back(
    office: Office, program: Program, name: str
) -> None:
    first = office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS, run_id="run_low"))
    program.one(Piece(name, COLUMNS, [("1", "A", "y")], KEYS))
    body = {"service": "collector", "run_id": "run_low"}
    status, answer = office.server.call("/v1/feeds/runs/rollback", body)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert rows_of(office, name) == [["1", "A", "y"]]
    assert first["state"] == "loaded"


# 여러 조각


def test_one_bad_piece_does_not_stop_the_next(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    good = Piece(name, COLUMNS, [("2", "A", "x")], KEYS)
    wrong_hash = Piece(name, COLUMNS, [("3", "A", "x")], KEYS, source={"content_sha256": "0" * 64})
    wrong_count = Piece(name, COLUMNS, [("3", "A", "x")], KEYS, table={"row_count": 0})
    wrong_shape = Piece(name, COLUMNS, [("3", "A"), ("4", "A", "x")], KEYS)
    changed = Piece(name, COLUMNS, [("2", "A", "y")], KEYS, run_id=good.run_id)
    unknown = Piece(name, COLUMNS, [], KEYS, table={"wat": 1})
    secret = Piece(name, COLUMNS, [], KEYS, slice="serviceKey=abcdefghijklmnop1234")
    ahead = Piece(name, COLUMNS, [], KEYS, collected_at="2100-01-01T00:00:00Z")
    ancient = Piece(name, COLUMNS, [], KEYS, collected_at="0001-01-01T00:00:00+09:00")
    last = Piece(name, COLUMNS, [("5", "A", "x")], KEYS)
    answers = program.send(
        good, wrong_hash, wrong_count, wrong_shape, changed, unknown, secret, ahead, ancient, last
    )
    assert [a["index"] for a in answers] == list(range(10))
    assert [a.get("state") or (a["error"]["code"], a["error"]["where"]) for a in answers] == [
        "loaded",
        ("invalid_request", "source.content_sha256"),
        ("invalid_request", "tables[0].row_count"),
        ("invalid_request", "rows"),
        ("conflict", "source.piece_no"),
        ("invalid_request", "tables[0].wat"),
        ("invalid_request", "source.slice"),
        ("invalid_request", "source.collected_at"),
        ("invalid_request", "source.collected_at"),
        "loaded",
    ]
    assert answers[5]["run_id"] is None
    assert answers[4]["run_id"] == good.run_id
    assert [row[0] for row in rows_of(office, name)] == ["1", "2", "5"]


def test_a_compressed_body_works_and_a_cut_one_stops(
    office: Office, program: Program, name: str
) -> None:
    first = Piece(name, COLUMNS, [("1", "A", "x")], KEYS)
    office.start(program, first)
    many = [Piece(name, COLUMNS, [(str(n), "B", "x")], KEYS, slice=str(n)) for n in range(5)]
    assert [a["state"] for a in program.send(*many, zipped=True)] == ["loaded"] * 5
    body = gzip.compress(first.body + Piece(name, COLUMNS, [("9", "C", "x")], KEYS).body)
    status, answer = program.call("/v1/batches/pieces", body[:-20], Content_Encoding="gzip")
    if status == 200:
        assert answer["data"]["pieces"][-1].get("error") or len(answer["data"]["pieces"]) == 1
    else:
        assert answer["error"]["code"] == "invalid_request"
    assert not [row for row in rows_of(office, name) if row[1] == "C"]
    for bad, encoding in ((b"not gzip", "gzip"), (first.body, "br"), (b"", "identity")):
        status, answer = program.call("/v1/batches/pieces", bad, Content_Encoding=encoding)
        assert (status, answer["error"]["code"]) == (400, "invalid_request")
    status, answer = program.call("/v1/batches/pieces", first.lines)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    # UTF-8이 아닌 행.
    other = Piece(name, COLUMNS, [("8", "가", "x")], KEYS).body.replace(
        "가".encode(), b"\xed\xa0\x80"
    )
    status, answer = program.call("/v1/batches/pieces", other)
    assert (status, answer["data"]["pieces"][0]["error"]["where"]) == (200, "rows")


def test_more_than_a_hundred_pieces_are_left_for_later(
    office: Office, program: Program, name: str
) -> None:
    pieces = [Piece(name, (), [], piece_no=n + 1, run_id="run_many") for n in range(101)]
    status, answer = program.call("/v1/batches/pieces", b"".join(p.body for p in pieces))
    assert (status, len(answer["data"]["pieces"])) == (200, 100)
    assert [note["code"] for note in answer["notes"]] == ["too_many_pieces"]


def test_a_busy_table_is_waited_for_once(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS))
    pieces = [Piece(name, COLUMNS, [(str(n), "A", "x")], KEYS, slice=str(n)) for n in (1, 2, 3)]
    free = f"(SELECT proposed_at IS NOT NULL FROM load.feed WHERE dataset = '{name}')"
    with held(office, name, free):
        (answer,) = program.send(*pieces)
        ask_db(office, f"UPDATE load.feed SET proposed_at = now() WHERE dataset = '{name}'")
    assert (answer["index"], answer["error"]["retry"]) == (0, "later")
    # 답에 없는 것까지 그대로 다시 보내면 된다.
    assert [a["state"] for a in program.send(*pieces)] == ["loaded"] * 3


# 나눠 보내기


def open_split(program: Program, piece: Piece) -> dict[str, Any]:
    status, answer = program.call("/v1/batches", json.dumps(piece.told).encode())
    assert status == 200, answer
    data: dict[str, Any] = answer["data"]
    return data


def send_part(program: Program, batch_id: int, no: int, body: bytes, **headers: str) -> int:
    digest = hashlib.sha256(body).hexdigest()
    path = f"/v1/batches/{batch_id}/parts/{no}?sha256={digest}"
    return program.call(path, body, "PUT", **headers)[0]


def test_a_big_piece_is_sent_in_parts(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "Z", "x")], KEYS))
    piece = Piece(name, COLUMNS, [(str(n), "A", f"제목 {n}") for n in range(5000)], KEYS)
    opened = open_split(program, piece)
    assert (opened["state"], opened["received_parts"], opened["report"]) == ("open", [], None)
    batch_id = opened["batch_id"]
    lines = piece.lines.splitlines(keepends=True)
    parts = [b"".join(lines[:2000]), b"".join(lines[2000:4500]), b"".join(lines[4500:])]
    assert send_part(program, batch_id, 1, b"garbage\n") == 200
    assert send_part(program, batch_id, 1, parts[0]) == 200
    assert send_part(program, batch_id, 3, gzip.compress(parts[2]), Content_Encoding="gzip") == 200
    path = f"/v1/batches/{batch_id}"
    assert program.call(path)[1]["data"]["received_parts"] == [1, 3]
    status, answer = program.call(f"{path}/finish", {"parts": 3})
    assert (status, answer["error"]["where"]) == (409, "parts")
    assert send_part(program, batch_id, 2, parts[1]) == 200
    # 끊겼다가 다시 알려도 받은 덩어리가 남아 있다.
    assert open_split(program, piece)["received_parts"] == [1, 2, 3]
    status, answer = program.call(f"{path}/finish", {"parts": 3})
    assert status == 200, answer
    assert report_of(answer["data"], "added") == (5000,)
    assert program.call(f"{path}/finish", {"parts": 3})[1]["data"] == answer["data"]
    assert program.call(path)[1]["data"] == answer["data"]
    assert open_split(program, piece) == answer["data"]
    assert send_part(program, batch_id, 1, parts[0]) == 409
    assert ask_db(office, f"SELECT count(*) FROM load.part WHERE batch_id = {batch_id}") == "0"


def test_a_stored_part_opens_only_with_the_token_that_sent_it(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS))
    piece = Piece(name, COLUMNS, [("1", "A", "알아볼 수 있는 글 marker")], KEYS)
    batch_id = open_split(program, piece)["batch_id"]
    assert send_part(program, batch_id, 1, piece.lines) == 200
    parts = f"SELECT count(*) FROM load.part WHERE batch_id = {batch_id}"
    assert ask_db(office, parts) == "1"
    assert ask_db(office, f"{parts} AND position('marker'::bytea IN body) > 0") == "0"
    # 다른 토큰으로 이으려면 덩어리를 다시 보내야 한다.
    other = office.program(name)
    path = f"/v1/batches/{batch_id}"
    assert other.call(path)[1]["data"]["received_parts"] == []
    assert other.call(f"{path}/finish", {"parts": 1})[0] == 409
    assert program.call(path)[1]["data"]["received_parts"] == [1]
    assert send_part(other, batch_id, 1, piece.lines) == 200
    assert other.call(f"{path}/finish", {"parts": 1})[1]["data"]["state"] == "loaded"


def test_fields_nobody_uses_are_not_kept(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("0", "A", "x")], KEYS))
    odd = {"evidence": "a\u0000b", "transform": {"\u0000": 1}}
    piece = Piece(name, COLUMNS, [("1", "A", "x")], KEYS, types={"title": odd})
    batch_id = open_split(program, piece)["batch_id"]
    assert send_part(program, batch_id, 1, piece.lines) == 200
    status, answer = program.call(f"/v1/batches/{batch_id}/finish", {"parts": 1})
    assert (status, answer["data"]["state"]) == (200, "loaded")
    named = {"quarantined": {"count": 1, "by_error": {"\u0000": 1}}}
    answer = program.one(Piece(name, COLUMNS, [("2", "A", "x")], KEYS, table=named))
    assert answer["error"]["code"] == "invalid_request"


def test_a_split_piece_waits_before_its_rows_are_sent(
    office: Office, program: Program, name: str
) -> None:
    piece = Piece(name, COLUMNS, [("1", "A", "x")], KEYS)
    assert open_split(program, piece)["reasons"] == ["new_table"]
    office.confirm(name)
    batch_id = open_split(program, piece)["batch_id"]
    status, answer = program.call(f"/v1/batches/{batch_id}/parts/1?sha256={'0' * 64}", b"", "PUT")
    assert (status, answer["error"]["where"]) == (400, "sha256")
    assert send_part(program, batch_id, 1, b'["1","A","y"]\n') == 200
    status, answer = program.call(f"/v1/batches/{batch_id}/finish", {"parts": 1})
    assert (status, answer["error"]["where"]) == (400, "source.content_sha256")
    # 틀린 덩어리만 다시 보내면 된다.
    assert send_part(program, batch_id, 1, piece.lines) == 200
    status, answer = program.call(f"/v1/batches/{batch_id}/finish", {"parts": 1})
    assert (status, answer["data"]["state"]) == (200, "loaded")


def test_another_program_cannot_see_a_piece(office: Office, program: Program, name: str) -> None:
    answer = office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    path = f"/v1/batches/{answer['batch_id']}"
    assert program.call(path)[0] == 200
    other = office.program("elsewhere")
    assert other.call(path)[0] == 404
    assert send_part(other, answer["batch_id"], 1, b"") == 404
    assert other.call(f"{path}/finish", {"parts": 0})[0] == 404


def test_the_person_sees_what_came(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS, run_id="run_shown"))
    feed = office.feed(name)
    assert (feed["table"], feed["mode"], feed["proposal"]) == (name, "upsert", None)
    assert feed["columns"] == {column: column for column in COLUMNS}
    (run,) = [run for run in office.feeds()["runs"] if run["run_id"] == "run_shown"]
    assert (run["loaded"], run["added"], run["datasets"]) == (1, 1, [name])
    assert (run["left_out"], run["missing"]) == (0, [[]])
    # 묻지 않고 넣었어도, 뺀 행과 오지 않은 컬럼은 보여 준다.
    rows = [(str(n), "A") for n in range(40)] + [(None, "A")]
    second = Piece(name, COLUMNS[:2], rows, KEYS, run_id="run_shown", piece_no=2)
    assert program.one(second)["state"] == "loaded"
    (run,) = [run for run in office.feeds()["runs"] if run["run_id"] == "run_shown"]
    assert (run["pieces"], run["added"], run["left_out"]) == (2, 40, 1)
    assert [COLUMNS[2]] in run["missing"]
    # 사람이 올린 파일의 목록에는 섞지 않는다.
    loads = office.server.ask("/v1/loads")["loads"]
    assert name not in [load["source_name"] for load in loads]
