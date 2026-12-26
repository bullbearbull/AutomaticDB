"""프로그램이 토큰으로 자료를 넣는다."""

from __future__ import annotations

import gzip
import hashlib
import itertools
import json
from collections.abc import Callable
from typing import Any

import pytest

from automaticdb.postgres import ACCESS_ROLE, LOADER_ROLE
from tests.conftest import KEEPER, WEB, Server, as_account
from tests.feeding import Office, Piece, Program, moment
from tests.loading import Load

KEYS = ("no", "corp")
COLUMNS = ("no", "corp", "title")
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
    keys = {"no": {"is_key": True, "type": "text"}, "corp": {"is_key": True, "type": "text"}}
    Load(office.server, text, name, new=keys).run()
    piece = Piece(name, ("id", "corp", "title"), [("1", "A", "프로그램")], ("id", "corp"))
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
    feed_id = office.feed(name)["feed_id"]
    for bad, code in (
        ({**plan, "columns": plan["columns"][:1]}, "conflict"),
        ({**plan, "table": "nope"}, "invalid_request"),
        (
            {**plan, "columns": [{"name": "id", "column": "nope"}, *plan["columns"][1:]]},
            "column_not_available",
        ),
    ):
        _, answer = office.server.call(f"/v1/feeds/{feed_id}/confirm", bad)
        assert answer["error"]["code"] == code, answer
    office.confirm(name, plan)
    assert report_of(program.one(piece), "added", "changed") == (0, 1)
    assert rows_of(office, name) == [["1", "A", "프로그램"], ["2", "A", "파일"]]


def test_a_table_without_keys_cannot_be_overwritten_by_row(
    office: Office, program: Program, name: str
) -> None:
    program.one(Piece(name, ("a",), [("1",)]))
    plan = office.plan(name)
    status, answer = office.server.call(
        f"/v1/feeds/{office.feed(name)['feed_id']}/confirm", {**plan, "mode": "upsert"}
    )
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert office.server.call(f"/v1/tables/{name}")[0] == 404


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
    assert program.one(piece) == answer
    seen = {"stops": ["too_many_wrong"], "deleted": 0, "changed": 0}
    path = f"/v1/feeds/pieces/{answer['batch_id']}"
    assert office.server.call(f"{path}/accept", {**seen, "changed": 1})[0] == 409
    office.server.ask(f"{path}/accept", seen)
    assert report_of(program.one(piece), "added") == (1,)
    assert office.server.call(f"{path}/refuse", b"")[0] == 409


def test_rows_the_sender_left_out_are_counted_too(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    told = {"rows_read": 10, "quarantined": {"count": 9, "by_error": {"misaligned_row": 9}}}
    piece = Piece(name, COLUMNS, [("2", "A", "x")], KEYS, table=told)
    answer = program.one(piece)
    assert (answer["reasons"], answer["report"]["quarantined"]) == (["too_many_wrong"], 9)
    office.server.ask(f"/v1/feeds/pieces/{answer['batch_id']}/refuse", b"")
    assert program.one(piece)["state"] == "refused"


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
    # 같은 부분의 더 옛것은 넣지 않는다.
    old = Piece(name, COLUMNS, [("3", "A", "x")], KEYS, slice="c", collected_at=moment(4))
    assert program.one(old)["state"] == "outdated"
    assert program.one(old)["state"] == "outdated"


def test_replacing_touches_only_the_same_slice(office: Office, program: Program, name: str) -> None:
    def piece(slice_: str, *rows: tuple[str, str]) -> Piece:
        return Piece(name, ("a", "b"), rows, mode="replace", slice=slice_)

    def now() -> list[list[Any]]:
        return sorted(office.server.rows(table=name, select=["a", "b"]))

    office.start(program, piece("x", ("1", "x"), ("1", "x"), ("2", "x")))
    program.one(piece("y", ("1", "x")))
    answer = program.one(piece("x", ("1", "x"), ("3", "x")))
    assert report_of(answer, "added", "unchanged", "deleted") == (1, 1, 2)
    assert now() == [["1", "x"], ["1", "x"], ["3", "x"]]
    # 되돌리면 앞의 판이 그대로 돌아온다.
    office.server.ask(f"/v1/loads/{answer['batch_id']}/rollback", b"")
    assert now() == [["1", "x"], ["1", "x"], ["1", "x"], ["2", "x"]]
    # 비운 판은 사람이 본 뒤에만 넣는다.
    empty = piece("x")
    answer = program.one(empty)
    assert (answer["reasons"], answer["report"]["deleted"]) == (["emptied"], 3)
    seen = {"stops": ["emptied"], "deleted": 3, "changed": 0}
    office.server.ask(f"/v1/feeds/pieces/{answer['batch_id']}/accept", seen)
    assert report_of(program.one(empty), "deleted") == (3,)
    assert now() == [["1", "x"]]


def test_a_shrunken_replacement_waits(office: Office, program: Program, name: str) -> None:
    def piece(count: int, columns: tuple[str, ...] = ("a", "b")) -> Piece:
        rows = [(str(n), "v")[: len(columns)] for n in range(count)]
        return Piece(name, columns, rows, mode="replace")

    office.start(program, piece(400))
    answer = program.one(piece(250))
    assert (answer["reasons"], answer["report"]["deleted"]) == (["too_many_deleted"], 150)
    answer = program.one(piece(400, ("a",)))
    assert "missing_columns" in answer["reasons"]
    assert answer["columns"] == ["b"]
    assert report_of(program.one(piece(350)), "deleted") == (50,)


def test_an_empty_piece_is_done_at_once(office: Office, program: Program, name: str) -> None:
    piece = Piece(name, (), [])
    assert report_of(program.one(piece), "row_count", "added") == (0, 0)
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    assert report_of(program.one(Piece(name, (), [])), "deleted") == (0,)
    assert len(rows_of(office, name)) == 1


def test_identity_numbers_wait_for_an_answer(office: Office, program: Program, name: str) -> None:
    office.start(program, Piece(name, COLUMNS, [("1", "A", "x")], KEYS))
    rows = [("2", "A", "담당 900101-1234567"), ("3", "A", "x")]
    piece = Piece(name, COLUMNS, rows, KEYS)
    answer = program.one(piece)
    assert (answer["reasons"], answer["columns"]) == (["numbers_found"], ["title"])
    assert program.one(piece) == answer
    path = f"/v1/feeds/pieces/{answer['batch_id']}/accept"
    seen = {"stops": ["numbers_found"], "deleted": 0, "changed": 0}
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
    left = as_account(office.server, WEB, LOADER_ROLE, "SELECT count(*) FROM load.part")
    assert left.stdout.strip() == "0", left.stderr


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
    answer = program.one(Piece(name, (), []))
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
