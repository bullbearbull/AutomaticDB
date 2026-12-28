"""CSV를 올려 표를 만들고, 더 넣고, 되돌린다."""

from __future__ import annotations

import os
import random
import signal
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from tests.conftest import KEEPER, WEB, Server, as_account, wait_for
from tests.loading import Load

KEY = {"is_key": True}
ORDERS = """발주번호,거래처,금액,발주일
A-1,가나,12000,2026-12-01
A-2,다라,,2026-12-02
A-3,마바,900.50,2026-12-03
"""


def orders(server: Server, table: str, text: str = ORDERS, **more: Any) -> Load:
    return Load(server, text, table, new={"baljubeonho": KEY}, **more)


def problem(answer: tuple[int, dict[str, Any]]) -> tuple[int, str, str]:
    status, body = answer
    return status, body["error"]["code"], body["error"]["message"]


def test_a_new_table_is_made_from_a_file(server: Server) -> None:
    load = orders(server, "made_new")
    report = load.run()
    assert (report["rows_read"], report["added"], report["rejected"]) == (3, 3, {})
    assert server.rows(table="made_new") == [
        ["A-1", "가나", "12000", "2026-12-01"],
        ["A-2", "다라", None, "2026-12-02"],
        ["A-3", "마바", "900.50", "2026-12-03"],
    ]
    seen = server.ask("/v1/tables/made_new")
    assert [(c["name"], c["type"], c["is_key"]) for c in seen["columns"]] == [
        ("baljubeonho", "text", True),
        ("georaecheo", "text", False),
        ("geumaek", "numeric", False),
        ("baljuil", "date", False),
    ]
    assert seen["columns"][1]["label"] == "거래처"
    # 다시 불러도 두 번 넣지 않고 처음의 답을 준다.
    status, again = load.finish()
    assert (status, again["data"]["report"]) == (200, report)
    assert len(server.rows(table="made_new")) == 3


def test_inspecting_and_checking_leave_nothing_behind(server: Server) -> None:
    load = orders(server, "never_made")
    load.inspect()
    assert load.open()[0] == 200
    status, answer = load.send()
    assert (status, answer["data"]["report"]["added"]) == (200, 3)
    assert server.call("/v1/tables/never_made")[0] == 404
    assert load.batch_id not in [one["batch_id"] for one in server.ask("/v1/loads")["loads"]]


def test_the_same_file_goes_in_once_until_it_is_undone(server: Server) -> None:
    first = orders(server, "only_once")
    first.run()
    again = Load(server, ORDERS, "only_once", mode="upsert")
    assert again.inspect()["loaded_batch_id"] == first.batch_id
    assert problem(again.open())[:2] == (409, "conflict")
    assert first.undo()[0] == 200
    assert server.rows(table="only_once") == []
    assert again.run()["added"] == 3


def test_upsert_changes_only_what_differs_and_undo_brings_it_back(server: Server) -> None:
    orders(server, "changing").run()
    before = server.rows(table="changing")
    text = (
        "발주번호,거래처,금액,발주일\n"
        "A-1,가나,12000.0,2026-12-01\nA-2,사아,77,2026-12-02\nA-4,새것,1,2026-12-04\n"
    )
    load = Load(server, text, "changing", mode="upsert")
    report = load.run()
    assert (report["added"], report["changed"], report["unchanged"]) == (1, 1, 1)
    assert server.rows(table="changing")[1] == ["A-2", "사아", "77", "2026-12-02"]
    assert len(server.rows(table="changing")) == 4
    assert load.undo()[0] == 200
    assert server.rows(table="changing") == before
    assert problem(load.undo())[:2] == (409, "conflict")


def test_a_missing_column_keeps_what_was_there(server: Server) -> None:
    orders(server, "partly").run()
    load = Load(server, "발주번호,거래처\nA-1,바뀜\nA-9,새것\n", "partly", mode="upsert")
    assert load.open()[1]["data"]["missing_columns"] == ["geumaek", "baljuil"]
    assert load.send()[0] == 200
    assert load.finish()[0] == 200
    rows = server.rows(table="partly")
    assert rows[0] == ["A-1", "바뀜", "12000", "2026-12-01"]
    assert rows[-1] == ["A-9", "새것", None, None]


def test_replace_asks_before_deleting_much(server: Server) -> None:
    orders(server, "replaced").run()
    before = server.rows(table="replaced")
    text = "발주번호,거래처,금액,발주일\nA-1,가나,12000,2026-12-01\n"
    load = Load(server, text, "replaced", mode="replace")
    assert load.open()[0] == 200
    assert load.send()[1]["data"]["report"]["stops"] == ["too_many_deleted"]
    assert problem(load.finish())[:2] == (409, "needs_confirmation")
    assert server.rows(table="replaced") == before
    assert load.finish("too_many_deleted")[0] == 200
    assert [row[0] for row in server.rows(table="replaced")] == ["A-1"]
    assert load.undo()[0] == 200
    assert server.rows(table="replaced") == before


def test_undo_goes_from_the_last(server: Server) -> None:
    first = orders(server, "layered")
    first.run()
    second = Load(server, "발주번호,거래처\nA-1,둘째\n", "layered", mode="upsert")
    second.run()
    status, code, message = problem(first.undo())
    assert (status, code) == (409, "conflict")
    assert str(second.batch_id) in message
    assert second.undo()[0] == 200
    assert first.undo()[0] == 200
    assert server.rows(table="layered") == []


@pytest.mark.parametrize("mode", ["append", "upsert", "replace"])
def test_undo_waits_for_a_later_file_with_the_same_rows(server: Server, mode: str) -> None:
    table = f"same_{mode}"
    first = orders(server, table)
    first.run()
    second = Load(server, ORDERS + "A-4,새것,1,2026-12-04\n", table, mode=mode)
    second.run("too_many_wrong")
    # 앞의 것만 되돌리면 뒤의 파일에도 있는 행이 사라진다.
    assert problem(first.undo())[:2] == (409, "conflict")
    assert len(server.rows(table=table)) == 4
    assert second.undo()[0] == 200
    assert first.undo()[0] == 200


def test_replace_asks_before_deleting_the_wrong_rows(server: Server) -> None:
    rows = [f"C-{n},이름{n},{n},2026-12-01\n" for n in range(1, 101)]
    head = "발주번호,거래처,금액,발주일\n"
    orders(server, "mostly_right", head + "".join(rows)).run()
    rows[4] = "C-5,이름5,5,2026-13-01\n"
    rows[5] = "C-6,이름6,6,2026-12-01,넘침\n"
    load = Load(server, head + "".join(rows), "mostly_right", mode="replace")
    assert load.open()[0] == 200
    report = load.send()[1]["data"]["report"]
    assert (report["deleted"], report["stops"]) == (2, ["wrong_and_deleted"])
    assert problem(load.finish())[:2] == (409, "needs_confirmation")
    assert load.finish("wrong_and_deleted")[0] == 200


def test_a_column_may_have_the_name_used_inside(server: Server) -> None:
    text = "번호,T,S\n1,3.5,가\n2,,나\n"
    Load(server, text, "short_names", new={"beonho": KEY}).run()
    before = server.rows(table="short_names")
    load = Load(server, "번호,T,S\n1,1.5,다\n2,2,라\n", "short_names", mode="upsert")
    assert load.run()["changed"] == 2
    assert load.undo()[0] == 200
    assert server.rows(table="short_names") == before


def test_more_rows_than_shown_are_not_deleted(server: Server) -> None:
    orders(server, "grown").run()
    load = Load(server, "발주번호,거래처\nA-1,가나\n", "grown", mode="replace")
    stops = ("too_many_deleted", "missing_columns")
    assert load.open()[0] == 200
    assert load.send()[1]["data"]["report"]["deleted"] == 2
    Load(server, "발주번호,거래처\nB-1,새것\nB-2,새것\n", "grown").run()
    # 두 행을 지운다고 보고 확인한 것이다.
    assert problem(load.finish(*stops))[:2] == (409, "conflict")
    assert len(server.rows(table="grown")) == 5
    assert load.send()[1]["data"]["report"]["deleted"] == 4
    assert load.finish(*stops)[0] == 200


def test_repeated_titles_go_where_they_went(server: Server) -> None:
    text = "번호,금액,금액,금액\n1,10,20,30\n"
    first = Load(server, text, "doubled", new={"beonho": KEY})
    plan = first.plan()
    assert [c["label"] for c in plan["new_table"]["columns"]] == [
        "번호",
        "금액",
        "금액 2",
        "금액 3",
    ]
    # 셋째 금액은 넣지 않는다.
    plan["columns"][3]["column"] = None
    del plan["new_table"]["columns"][3]
    first.batch_id = server.ask("/v1/loads", plan)["batch_id"]
    assert first.send()[0] == 200
    assert first.finish()[0] == 200
    later = Load(server, text.replace("1,10", "2,11"), "doubled").inspect()["columns"]
    assert [c["column"] for c in later] == ["beonho", "geumaek", "geumaek_2", None]
    assert [c["skipped_before"] for c in later] == [False, False, False, True]
    # 하나뿐이면 앞의 셋과 같은 열인지 알 수 없다. 이름이 같은 컬럼을 권한다.
    single = Load(server, "번호,금액\n3,12\n", "doubled").inspect()["columns"]
    assert [c["column"] for c in single] == ["beonho", "geumaek"]


def test_a_long_title_is_cut_for_the_label(server: Server) -> None:
    title = "지난 한 해 동안 이용한 서비스 가운데 가장 마음에 든 것은 무엇이었는지 " * 3
    Load(server, f"번호,{title}\n1,가\n", "survey", new={"beonho": KEY}).run()
    label = server.ask("/v1/tables/survey")["columns"][1]["label"]
    assert title.startswith(label) and 50 < len(label) <= 60


def test_leading_zeros_do_not_overwrite_another_row(server: Server) -> None:
    Load(server, "순번,값\n7,가\n", "numbered", new={"sunbeon": {**KEY, "type": "bigint"}}).run()
    load = Load(server, "순번,값\n007,나\n+8,다\n9,라\n", "numbered", mode="upsert")
    assert load.run("too_many_wrong")["rejected"] == {"cast_error": 2}
    assert server.rows(table="numbered") == [["7", "가"], ["9", "라"]]


def test_the_widest_file_goes_in(server: Server) -> None:
    head = ",".join(f"c{n}" for n in range(300))
    load = Load(server, f"{head}\n{','.join(['가나다라마바사'] * 300)}\n", "widest", new={})
    assert load.run()["added"] == 1


def test_a_key_too_long_for_the_index_is_told_before(server: Server) -> None:
    # 압축되지 않는 글자.
    chars = random.Random(7).choices([chr(n) for n in range(0xAC00, 0xD7A3)], k=1300)
    first, second, short = "".join(chars[:400]), "".join(chars[400:810]), "".join(chars[810:1200])
    text = f"가,나,다\n{first},{second},1\n{first},{short},2\n"
    load = Load(server, text, "long_key", new={"ga": KEY, "na": KEY})
    assert load.run("too_many_wrong")["rejected"] == {"cast_error": 1}


@pytest.mark.parametrize(
    "change",
    [
        {"action": "column.type", "type": "bigint"},
        {"action": "column.replacement", "replacement": "other"},
    ],
)
def test_a_changed_column_is_checked_again(server: Server, change: dict[str, Any]) -> None:
    table = change["action"].replace(".", "_")
    subject = {"answer": "no_column"}
    Load(server, "번호,비고\n1,\n", table, new={"beonho": KEY}, subject=subject).run()
    load = Load(server, "번호,비고\n2,007\n", table)
    assert load.open()[0] == 200
    assert load.send()[0] == 200
    server.ask("/v1/changes", {**change, "table": table, "column": "bigo"})
    assert problem(load.finish())[:2] == (409, "conflict")
    assert server.rows(table=table) == [["1", None]]
    # 다시 검사하면 새 설정대로 본다.
    assert load.send()[0] == 200
    status, _ = load.finish("too_many_wrong")
    if "type" in change:
        assert (status, server.rows(table=table)) == (400, [["1", None]])
    else:
        assert (status, server.rows(table=table)[1]) == (200, ["2", "[가림]"])


def test_a_column_that_took_another_name_is_checked_again(server: Server) -> None:
    orders(server, "swapped_names", "발주번호,갑,을\nA-1,가,나\n").run()
    load = Load(server, "발주번호,갑\nA-2,다\n", "swapped_names")
    assert load.open()[0] == 200
    assert load.send()[0] == 200
    for old, new in (("gap", "rest"), ("eul", "gap")):
        change = {"action": "column.rename", "table": "swapped_names", "column": old, "to": new}
        server.ask("/v1/changes", change)
    assert problem(load.finish())[:2] == (409, "conflict")


def test_wrong_rows_are_kept_out_and_told_by_line(server: Server) -> None:
    orders(server, "with_errors").run()
    good = "".join(f"B-{n},가나,{n},2026-12-01\n" for n in range(100))
    text = (
        "발주번호,거래처,금액,발주일\n"
        "B-x,가나,미정,2026-12-01\n"
        ",가나,1,2026-12-01\n"
        "B-y,나사, 10개,1,2026-12-01\n"
        "B-1,겹침,1,2026-12-01\n"
        "A-1,이미,1,2026-12-01\n" + good
    )
    load = Load(server, text, "with_errors")
    report = load.run()
    assert report["rejected"] == {
        "cast_error": 1,
        "not_null_violation": 1,
        "misaligned_row": 1,
        "pk_duplicate": 2,
    }
    assert (report["rows_read"], report["added"]) == (105, 100)
    seen = server.ask(f"/v1/loads/{load.batch_id}")["rejected_rows"]
    assert [(row["line"], row["error"], row["column"]) for row in seen] == [
        (2, "cast_error", "geumaek"),
        (3, "not_null_violation", "baljubeonho"),
        (4, "misaligned_row", None),
        (6, "pk_duplicate", None),
        (8, "pk_duplicate", None),
    ]
    # 받은 값은 어디에도 돌려주지 않는다.
    assert "미정" not in str(server.ask(f"/v1/loads/{load.batch_id}"))


def test_too_many_wrong_rows_stop_the_load(server: Server) -> None:
    text = ORDERS.replace("12000", "만이천")
    load = orders(server, "mostly_wrong", text)
    load.new = {"baljubeonho": KEY, "geumaek": {"type": "numeric"}}
    assert load.open()[0] == 200
    assert load.send()[1]["data"]["report"]["stops"] == ["too_many_wrong"]
    assert problem(load.finish())[:2] == (409, "needs_confirmation")
    # 멈추면 표도 만들지 않는다.
    assert server.call("/v1/tables/mostly_wrong")[0] == 404
    assert load.finish("too_many_wrong")[1]["data"]["report"]["added"] == 2


def test_repeated_keys_leave_the_last_row(server: Server) -> None:
    orders(server, "repeated").run()
    rows = "".join(f"C-{n},가나,{n},2026-12-01\n" for n in range(60))
    text = f"발주번호,거래처,금액,발주일\n{rows}C-1,나중,5,2026-12-01\nC-2,가나,2,2026-12-01\n"
    report = Load(server, text, "repeated", mode="upsert").run()
    assert (report["superseded"], report["same_twice"], report["added"]) == (1, 1, 60)
    found = server.rows(
        table="repeated", where=[{"column": "baljubeonho", "op": "eq", "value": "C-1"}]
    )
    assert found == [["C-1", "나중", "5", "2026-12-01"]]


def test_a_table_without_a_key_gets_shuffled_numbers(server: Server) -> None:
    text = "이름표,값\n" + "".join(f"줄,{n}\n" for n in range(300))
    Load(server, text, "no_key", new={}).run()
    rows = server.rows(table="no_key", limit=1000)
    assert sorted(int(row[2]) for row in rows) == list(range(1, 301))
    assert [int(row[1]) for row in rows] != list(range(300))
    more = Load(server, "이름표,값\n줄,9\n", "no_key")
    assert more.run()["added"] == 1
    upsert = Load(server, "이름표,값\n줄,8\n", "no_key", mode="upsert")
    assert problem(upsert.open())[:2] == (400, "invalid_request")


def test_replace_tells_how_many_linked_rows_it_leaves(server: Server) -> None:
    parents = "".join(f"T-{n:02d},상호{n}\n" for n in range(1, 11))
    Load(
        server, "거래처번호,이름\n" + parents, "linked_parents", new={"georaecheobeonho": KEY}
    ).run()
    # T-04를 가리키는 자식 행이 아홉 개 있다.
    children = "".join(f"{n},T-{n % 4 + 1:02d}\n" for n in range(1, 29)) + "90,T-04\n91,T-04\n"
    Load(
        server,
        "번호,거래처\n" + children,
        "linked_children",
        new={"beonho": KEY, "georaecheo": {"type": "text"}},
    ).run()
    made = server.ask(
        "/v1/changes",
        {
            "action": "column.relation",
            "table": "linked_children",
            "column": "georaecheo",
            "to_table": "linked_parents",
        },
    )
    assert made["orphans"] == 0
    text = "거래처번호,이름\n" + "".join(f"T-{n:02d},상호{n}\n" for n in range(1, 11) if n != 4)
    load = Load(server, text, "linked_parents", mode="replace")
    assert load.open()[0] == 200
    status, answer = load.send()
    report = answer["data"]["report"]
    assert (status, report["deleted"], report["linked"]) == (200, 1, 9)
    # 가리키는 행의 값은 옮기지 않고, 검사는 어느 표도 바꾸지 않는다.
    assert "T-04" not in str(report)
    assert len(server.rows(table="linked_parents")) == 10
    assert len(server.rows(table="linked_children")) == 30
    assert load.finish()[0] == 200
    assert load.finish()[1]["data"]["report"]["linked"] == 9


def test_rows_of_the_same_table_are_not_counted_as_linked(server: Server) -> None:
    text = "번호,상사\nA,\nB,A\nC,B\nD,B\nE,A\nF,A\n"
    Load(server, text, "staff", new={"beonho": KEY, "sangsa": {"type": "text"}}).run()
    relation = {"action": "column.relation", "table": "staff", "column": "sangsa"}
    server.ask("/v1/changes", {**relation, "to_table": "staff"})
    # B가 나가고, B를 가리키던 행도 A를 가리키게 되었다.
    text = "번호,상사\nA,\nC,A\nD,A\nE,A\nF,A\n"
    report = Load(server, text, "staff", mode="replace").run()
    assert (report["deleted"], report["changed"], report["linked"]) == (1, 2, 0)
    # 표에는 있어도 파일에 없으면 지워진다. 지워질 행을 가리키면 넣지 않는다.
    text = "번호,상사\nA,\n" + "".join(f"{n},A\n" for n in "CDEFGHIJKLMNOPQRSTUVW") + "X,C\nY,Z\n"
    report = Load(server, text, "staff", mode="replace").run()
    assert report["rejected"] == {"fk_orphan": 1}
    text = text.replace("C,A\n", "").replace("Y,Z\n", "")
    report = Load(server, text, "staff", mode="replace").run("wrong_and_deleted")
    assert (report["rejected"], report["deleted"]) == ({"fk_orphan": 1}, 2)


def test_a_relation_keeps_out_rows_that_point_nowhere(server: Server) -> None:
    Load(server, "거래처번호,이름\n10,가\n20,나\n", "parents", new={"georaecheobeonho": KEY}).run()
    children = {"beonho": KEY}
    Load(
        server, "번호,거래처\n1,10\n", "children", new={**children, "georaecheo": {"type": "text"}}
    ).run()
    made = server.ask(
        "/v1/changes",
        {
            "action": "column.relation",
            "table": "children",
            "column": "georaecheo",
            "to_table": "parents",
        },
    )
    assert made["orphans"] == 0
    assert server.ask("/v1/tables/children")["columns"][1]["refers_to"] == (
        "parents.georaecheobeonho"
    )
    text = "번호,거래처\n" + "".join(f"{n},20\n" for n in range(2, 40)) + "99,77\n"
    load = Load(server, text, "children")
    assert load.run()["rejected"] == {"fk_orphan": 1}


def test_a_column_is_added_and_the_old_rows_stay(server: Server) -> None:
    orders(server, "growing").run()
    server.ask(
        "/v1/changes",
        {
            "action": "column.add",
            "table": "growing",
            "new": {"name": "memo", "label": "메모", "type": "text", "sensitivity": "L0"},
        },
    )
    load = Load(
        server, "발주번호,메모\nA-1,급함\n", "growing", mode="upsert", into={"메모": "memo"}
    )
    load.run()
    assert server.rows(table="growing")[0] == ["A-1", "가나", "12000", "2026-12-01", "급함"]
    # 지난번에 어느 열을 어디에 넣었는지 기억한다.
    later = Load(server, "발주번호,메모\nA-2,느긋\n", "growing")
    assert [c["column"] for c in later.inspect()["columns"]] == ["baljubeonho", "memo"]
    assert load.undo()[0] == 200
    assert server.rows(table="growing")[0][-1] is None


def test_renaming_a_column_does_not_break_undo(server: Server) -> None:
    orders(server, "renamed").run()
    load = Load(server, "발주번호,거래처\nA-1,둘째\n", "renamed", mode="upsert")
    load.run()
    server.ask(
        "/v1/changes",
        {"action": "column.rename", "table": "renamed", "column": "georaecheo", "to": "partner"},
    )
    assert load.undo()[0] == 200
    assert server.rows(table="renamed", select=["partner"])[0] == ["가나"]


def test_the_sample_tables_do_not_take_files(server: Server) -> None:
    load = Load(server, "supplier_id,supplier_name\n9,새것\n", "sample_supplier")
    assert problem(load.open())[:2] == (400, "invalid_request")


@pytest.mark.parametrize(
    ("body", "word"),
    [
        (b"", "빈 파일"),
        (b"PK\x03\x04\x00\x00", "CSV로"),
        ("제목,둘\n".encode(), "행이 없습니다"),
        ('제목,둘\n"열고,1\n2,3\n'.encode(), "2번째 줄"),
    ],
)
def test_unusable_files_are_told_why(server: Server, body: bytes, word: str) -> None:
    status, answer = server.call("/v1/loads/inspect", body)
    assert status == 400
    assert word in answer["error"]["message"]


@pytest.mark.parametrize("rows", [14_000_000, 24_000_000])
def test_too_large_a_file_is_refused(server: Server, rows: int) -> None:
    status, answer = server.call("/v1/loads/inspect", b"a,b\n" + b"1,2\n" * rows)
    assert (status, answer["error"]["code"]) == (413, "too_large")


def test_another_file_cannot_take_the_place(server: Server) -> None:
    load = orders(server, "swapped")
    assert load.open()[0] == 200
    load.text = ORDERS.replace("가나", "다른")
    assert problem(load.send())[:2] == (409, "conflict")
    assert problem(load.finish())[:2] == (409, "conflict")


def test_checking_does_not_wait_for_another_big_file(server: Server) -> None:
    load = orders(server, "beside")
    assert load.open()[0] == 200
    hold = "LOCK TABLE load.staged_row IN SHARE UPDATE EXCLUSIVE MODE; PERFORM pg_sleep(4)"
    with ThreadPoolExecutor() as threads:
        held = threads.submit(as_account, server, WEB, "loader", f"DO $$ BEGIN {hold}; END $$")
        time.sleep(1.5)
        started = time.monotonic()
        assert load.send()[0] == 200
        assert time.monotonic() - started < 2
        assert held.result().returncode == 0


def test_the_same_file_from_two_places_goes_in_once(server: Server) -> None:
    orders(server, "raced").run()
    text = ORDERS + "A-9,늦게,1,2026-12-09\n"
    both = [Load(server, text, "raced", mode="upsert") for _ in range(2)]
    for load in both:
        assert load.open()[0] == 200
        assert load.send()[0] == 200
    with ThreadPoolExecutor() as threads:
        answers = list(threads.map(lambda load: load.finish(), both))
    assert sorted(status for status, _ in answers) == [200, 409]
    assert len(server.rows(table="raced")) == 4


def test_a_table_made_by_one_answer_is_not_made_twice(server: Server) -> None:
    load = orders(server, "pressed_twice")
    assert load.open()[0] == 200
    assert load.send()[0] == 200
    with ThreadPoolExecutor() as threads:
        answers = list(threads.map(lambda _: load.finish(), range(3)))
    assert [status for status, _ in answers] == [200] * 3, answers
    assert len(server.rows(table="pressed_twice")) == 3


def test_the_loader_cannot_change_the_shape_of_a_table(server: Server) -> None:
    orders(server, "guarded").run()
    for statement in (
        "ALTER TABLE business.guarded ADD COLUMN x int",
        "DROP TABLE business.guarded",
        "UPDATE catalog.column_entry SET sensitivity = 'L0'",
        "DELETE FROM catalog.change_history",
        "SELECT handle FROM access.account",
    ):
        answer = as_account(server, WEB, "loader", statement)
        assert answer.returncode != 0, statement
        assert "InsufficientPrivilege" in answer.stderr
    assert as_account(server, KEEPER, "schema_writer", "SELECT 1").returncode == 0


def test_a_crash_between_checking_and_loading_is_noticed(
    new_server: Callable[[], Server],
) -> None:
    one = new_server()
    one.start()
    device = one.register()
    load = orders(one, "crashed")
    assert load.open()[0] == 200
    assert load.send()[0] == 200
    place = one.home / "postgres" / "data" / "postmaster.pid"
    pid = int(place.read_text().split()[0])
    os.kill(pid, signal.SIGQUIT)
    wait_for(
        lambda: place.exists() and not place.read_text().startswith(f"{pid}\n"), "DB가 다시 켜지기"
    )
    wait_for(one.healthy, "웹이 DB에 다시 붙기")
    one.log_in(device)
    assert problem(load.finish())[:2] == (409, "conflict")
    assert load.send()[0] == 200
    wait_for(lambda: load.finish()[0] == 200, "넣기")
    assert len(one.rows(table="crashed")) == 3
    one.stop()
