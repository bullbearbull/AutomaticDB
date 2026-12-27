"""프로그램이 보낸 자료를 묶음마다 통째로 바꾼다."""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from typing import Any

import pytest

from automaticdb.postgres import LOADER_ROLE
from tests.conftest import WEB, Server, as_account
from tests.feeding import Office, Piece, Program, hours_from_now, moment
from tests.loading import Load

COLUMNS = ("area", "month", "price")
KEYS = ("area", "month")
_names = itertools.count(1)

Row = tuple[str | None, ...]


@pytest.fixture(scope="module")
def office(new_server: Callable[[], Server]) -> Office:
    return Office(new_server())


@pytest.fixture
def name() -> str:
    """시험마다 다른 자료."""
    return f"deals_{next(_names)}"


@pytest.fixture
def program(office: Office, name: str) -> Program:
    return office.program(name)


def deals(name: str, *rows: Row, at: int | str | None = None, **change: Any) -> Piece:
    """거래의 묶음들. `at`은 수집한 때다."""
    if at is not None:
        change["collected_at"] = moment(at) if isinstance(at, int) else at
    settings: dict[str, Any] = {"keys": KEYS, "mode": "replace", **change}
    return Piece(name, COLUMNS, rows, **settings)


def rows_of(office: Office, name: str) -> list[tuple[Any, ...]]:
    rows = office.server.rows(table=name, select=list(COLUMNS), limit=1000)
    return sorted((tuple(row) for row in rows), key=str)


def count_rows(office: Office, name: str) -> int:
    return len(office.server.rows(table=name, select=["area"], limit=1000))


def report_of(answer: dict[str, Any], *names: str) -> tuple[Any, ...]:
    assert answer["state"] == "loaded", answer
    return tuple(answer["report"][one] for one in names)


def undo(office: Office, answer: dict[str, Any]) -> int:
    return office.server.call(f"/v1/loads/{answer['batch_id']}/rollback", b"")[0]


def undo_run(office: Office, run_id: str) -> tuple[int, str]:
    """수집 하나를 되돌린다. 되지 않으면 까닭을 돌려준다."""
    body = {"service": "collector", "run_id": run_id}
    status, answer = office.server.call("/v1/feeds/runs/rollback", body)
    return status, "" if status == 200 else answer["error"]["message"]


def into(name: str, group_by: tuple[str, ...] = KEYS, **change: Any) -> dict[str, Any]:
    """이미 있는 표에 묶음마다 바꾸어 넣는 확정."""
    columns = [{"name": one, "column": one} for one in COLUMNS]
    plan = {"table": name, "mode": "replace", "group_by": list(group_by), "columns": columns}
    return {**plan, **change}


def ask_db(office: Office, question: str) -> str:
    answer = as_account(office.server, WEB, LOADER_ROLE, question)
    assert answer.returncode == 0, answer.stderr
    return answer.stdout.strip()


# 바꾸는 범위


def test_only_the_groups_that_came_are_replaced(
    office: Office, program: Program, name: str
) -> None:
    first = [("종로", "01", "5"), ("종로", "02", "6"), ("종로", "02", "7"), ("중구", "02", "8")]
    office.start(program, deals(name, *first, slice="01~02"))
    # 받은 기간이 달라도, 겹친 달이 두 번 들어가지 않는다.
    later = deals(
        name, ("종로", "02", "7"), ("종로", "02", "9"), ("종로", "03", "1"), slice="02~03"
    )
    counts = report_of(program.one(later), "added", "unchanged", "deleted", "changed")
    assert counts == (2, 1, 1, 0)
    assert rows_of(office, name) == [
        ("종로", "01", "5"),
        ("종로", "02", "7"),
        ("종로", "02", "9"),
        ("종로", "03", "1"),
        ("중구", "02", "8"),
    ]


def test_rows_that_look_the_same_are_all_kept(office: Office, program: Program, name: str) -> None:
    same = ("종로", "01", "5")
    office.start(program, deals(name, same, same, same))
    assert report_of(program.one(deals(name, same, same)), "unchanged", "deleted") == (2, 1)
    assert report_of(program.one(deals(name, *[same] * 4)), "unchanged", "added") == (2, 2)
    assert rows_of(office, name) == [same] * 4


def test_groups_with_close_names_stay_apart(office: Office, program: Program, name: str) -> None:
    others: list[Row] = [
        ("ab", "c", "1"),
        ("a", "bc", "2"),
        ("1", None, "3"),
        (None, "1", "4"),
        ("01", None, "5"),
        ("a\\", "x", "6"),
        ("a\\\\", "x", "7"),
        ("\\x41", "x", "8"),
        ("A", "x", "9"),
        (None, None, "10"),
    ]
    office.start(program, deals(name, *others))
    for index, (area, month, _) in enumerate(others):
        piece = deals(name, (area, month, f"새 {index}"))
        assert report_of(program.one(piece), "added", "deleted") == (1, 1), (area, month)
    kept = [(area, month, f"새 {index}") for index, (area, month, _) in enumerate(others)]
    assert rows_of(office, name) == sorted(kept, key=str)


def test_an_empty_piece_and_a_group_of_wrong_rows_delete_nothing(
    office: Office, program: Program, name: str
) -> None:
    first = deals(
        name, ("종로", "01", "5"), ("중구", "01", "6"), types={"price": {"type": "bigint"}}
    )
    office.start(program, first)
    assert report_of(program.one(deals(name)), "deleted") == (0,)
    wrong = deals(name, ("종로", "01", "다섯"), *[("강남", "01", str(n)) for n in range(30)])
    counts = report_of(program.one(wrong), "added", "deleted", "rejected")
    assert counts == (30, 0, {"cast_error": 1})
    assert ("종로", "01", "5") in rows_of(office, name)


def test_rows_from_a_file_belong_to_their_group(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, deals(name, ("종로", "01", "5"), at=1))
    Load(office.server, "area,month,price\n종로,01,6\n중구,01,7\n", name).run()
    # 파일보다 앞서 수집한 것은 그 묶음을 바꾸지 않는다.
    old = deals(name, ("종로", "01", "9"), ("강남", "01", "9"), at=2)
    assert report_of(program.one(old), "kept_newer", "added") == (1, 1)
    new = deals(name, ("종로", "01", "9"), at=hours_from_now(1))
    assert report_of(program.one(new), "deleted", "added") == (2, 1)
    assert rows_of(office, name) == [("강남", "01", "9"), ("종로", "01", "9"), ("중구", "01", "7")]


# 앞뒤


def test_a_group_a_later_piece_sent_is_left_alone(
    office: Office, program: Program, name: str
) -> None:
    first, back = ("종로", "01", "5"), ("종로", "01", "6")
    office.start(program, deals(name, first, at=1))
    # 값이 바뀌었다가 돌아왔고, 그 사이의 것이 가장 늦게 온다.
    assert report_of(program.one(deals(name, first, at=9)), "unchanged") == (1,)
    late = program.one(deals(name, back, back, ("중구", "01", "7"), at=5))
    assert report_of(late, "kept_newer", "added", "deleted") == (2, 1, 0)
    assert rows_of(office, name) == [first, ("중구", "01", "7")]
    # 두고 간 묶음은 보낸 것으로 치지 않는다.
    assert report_of(program.one(deals(name, back, at=4)), "kept_newer") == (1,)
    assert report_of(program.one(deals(name, back, at=10)), "added", "deleted") == (1, 1)


def test_a_file_over_the_whole_table_is_newer_than_every_group(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, deals(name, ("종로", "01", "5"), ("중구", "01", "7"), at=1))
    text = "area,month,price\n중구,01,8\n"
    Load(office.server, text, name, mode="replace").run("too_many_deleted")
    # 파일에 없어 지워진 묶음을, 파일보다 앞서 수집한 것이 되살리지 않는다.
    late = program.one(deals(name, ("종로", "01", "5"), ("중구", "01", "7"), at=2))
    assert report_of(late, "kept_newer", "added") == (2, 0)
    assert rows_of(office, name) == [("중구", "01", "8")]


def test_groups_cut_another_way_are_not_compared(
    office: Office, program: Program, name: str
) -> None:
    row = ("종로", "01", "5")
    first = office.start(program, deals(name, row, at=1))
    same = program.one(deals(name, row, at=9))
    assert report_of(same, "unchanged") == (1,)
    # 묶음을 가르는 컬럼을 다시 정한 뒤에, 앞서 수집한 것이 늦게 온다.
    late = deals(name, ("종로", "01", "옛것"), keys=("area",), at=5)
    assert program.one(late)["reasons"] == ["keys_changed"]
    office.confirm(name, into(name, ("area",)))
    kept = program.one(late)
    assert report_of(kept, "kept_newer", "added", "deleted") == (1, 0, 0)
    newest = program.one(deals(name, row, keys=("area",), at=10))
    assert report_of(newest, "unchanged") == (1,)
    # 뒤의 것이 있다고 본 행을, 앞의 것을 되돌려 없애지 않는다.
    assert undo(office, first) == 409
    for answer in (newest, kept, same, first):
        assert undo(office, answer) == 200
    assert rows_of(office, name) == []


# 되돌리기


def test_a_file_under_later_groups_is_not_undone_first(
    office: Office, program: Program, name: str
) -> None:
    first = [("종로", "01", "5"), ("중구", "01", "7")]
    office.start(program, deals(name, *first, at=1))
    text = "area,month,price\n중구,01,8\n"
    file = Load(office.server, text, name, mode="replace")
    file.run("too_many_deleted")
    again = program.one(deals(name, ("종로", "01", "6"), at=hours_from_now(1)))
    # 파일이 지운 묶음을 뒤의 조각이 새로 넣었다. 파일부터 되돌리면 두 번 들어간다.
    assert file.undo()[0] == 409
    assert (undo(office, again), file.undo()[0]) == (200, 200)
    assert rows_of(office, name) == first


def test_runs_that_came_mixed_are_undone(office: Office, program: Program, name: str) -> None:
    first = [("종로", "01", "0"), ("종로", "02", "0")]
    office.start(program, deals(name, *first, at=1))
    one, other = f"{name}_one", f"{name}_other"
    for run_id, piece_no, month in ((one, 1, "01"), (other, 1, "02"), (one, 2, "02")):
        piece = deals(name, ("종로", month, run_id), run_id=run_id, piece_no=piece_no, at=9)
        assert program.one(piece)["state"] == "loaded"
    # 앞 수집의 뒤 조각이 나중 수집의 묶음을 바꿨다. 까닭에 그 수집의 이름이 있다.
    status, message = undo_run(office, other)
    assert status == 409
    assert f"수집 {one}의 2번 조각" in message
    assert undo_run(office, one) == (200, "")
    assert undo_run(office, other) == (200, "")
    assert rows_of(office, name) == first


def test_only_pieces_that_share_a_group_are_undone_in_order(
    office: Office, program: Program, name: str
) -> None:
    first = office.start(program, deals(name, ("종로", "01", "5"), ("중구", "01", "5"), at=1))
    second = program.one(deals(name, ("종로", "01", "6"), ("종로", "01", "7"), at=2))
    other = program.one(deals(name, ("강남", "01", "6"), at=3))
    same = program.one(deals(name, ("강남", "01", "6"), at=4))
    assert undo(office, first) == 409
    assert undo(office, other) == 409
    # 뒤에 온 것이 있어도, 묶음이 겹치지 않으면 되돌린다.
    assert undo(office, second) == 200
    assert undo(office, first) == 200
    assert rows_of(office, name) == [("강남", "01", "6")]
    assert (undo(office, same), undo(office, other)) == (200, 200)
    assert rows_of(office, name) == []
    noted = "SELECT count(*) FROM load.batch_group JOIN load.batch USING (batch_id)"
    assert ask_db(office, f"{noted} WHERE table_name = '{name}'") == "0"


def test_what_was_left_alone_blocks_the_undo(office: Office, program: Program, name: str) -> None:
    office.start(program, deals(name, ("종로", "01", "5"), at=1))
    newest = program.one(deals(name, ("종로", "01", "틀림"), at=9))
    late = program.one(deals(name, ("종로", "01", "맞음"), ("중구", "01", "7"), at=5))
    assert report_of(late, "kept_newer") == (1,)
    # 가장 새것만 되돌리면, 두고 간 행이 표에 없게 된다.
    assert undo(office, newest) == 409
    assert undo(office, late) == 200
    assert undo(office, newest) == 200
    assert rows_of(office, name) == [("종로", "01", "5")]


def test_a_file_under_a_group_is_not_undone_first(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, deals(name, ("종로", "01", "5"), at=1))
    file = Load(office.server, "area,month,price\n중구,01,7\n", name)
    file.run()
    kept = program.one(deals(name, ("중구", "01", "7"), at=hours_from_now(1)))
    assert report_of(kept, "unchanged") == (1,)
    assert file.undo()[0] == 409
    assert undo(office, kept) == 200
    assert file.undo()[0] == 200


# 멈추기


def test_deleting_many_rows_waits_for_a_person(office: Office, program: Program, name: str) -> None:
    rows = [("종로", "01", str(n)) for n in range(300)]
    # 다른 묶음이 많아도, 이번에 온 묶음에서 얼마나 지우는지로 본다.
    others = [("중구", "01", str(n)) for n in range(600)]
    office.start(program, deals(name, *rows, *others))
    # 100행까지는 비율이 커도 묻지 않는다.
    assert report_of(program.one(deals(name, *rows[:200])), "deleted") == (100,)
    before = deals(name, *rows[:200], *[("종로", "01", f"새 {n}") for n in range(10)])
    stopped = deals(name, *rows[:50])
    answer = program.one(stopped)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
    assert count_rows(office, name) == 800
    # 다른 묶음을 함께 보내도, 하나가 거의 비면 멈춘다.
    mixed = program.one(deals(name, *others, *rows[:50]))
    assert (mixed["state"], mixed["reasons"]) == ("waiting", ["too_many_deleted"])
    held = f"SELECT count(*) FROM load.batch_group WHERE batch_id = {answer['batch_id']}"
    assert ask_db(office, held) == "0"

    # 보고 넣기로 한 뒤에 지울 행이 늘었으면 다시 묻는다.
    office.accept(answer["batch_id"], "too_many_deleted", deleted=150)
    assert report_of(program.one(before), "added", "deleted") == (10, 0)
    assert program.one(stopped)["state"] == "waiting"
    office.accept(answer["batch_id"], "too_many_deleted", deleted=160)
    assert report_of(program.one(stopped), "deleted", "unchanged") == (160, 50)
    assert count_rows(office, name) == 650
    # 되돌리면 지운 행이 모두 돌아온다.
    assert undo(office, answer) == 200
    assert count_rows(office, name) == 810


def test_a_wrong_row_and_a_deleted_row_wait_together(
    office: Office, program: Program, name: str
) -> None:
    numbers = {"price": {"type": "bigint"}}
    many = [("강남", "01", str(n)) for n in range(100)]
    office.start(program, deals(name, ("종로", "01", "5"), ("종로", "01", "6"), types=numbers))
    # 5가 있던 행은 보냈는데도 지워진다.
    piece = deals(name, ("종로", "01", "5원"), ("종로", "01", "6"), *many)
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["wrong_and_deleted"])
    office.accept(answer["batch_id"], "wrong_and_deleted", deleted=1, left_out=1)
    counts = report_of(program.one(piece), "added", "unchanged", "deleted", "rejected")
    assert counts == (100, 1, 1, {"cast_error": 1})


def test_a_column_that_stops_coming_waits(office: Office, program: Program, name: str) -> None:
    office.start(program, deals(name, ("종로", "01", "5"), ("중구", "01", None)))

    def without(area: str) -> Piece:
        return Piece(name, KEYS, [(area, "01")], KEYS, "replace")

    # 지우는 행에 값이 없으면 잃는 것도 없다.
    assert report_of(program.one(without("중구")), "unchanged") == (1,)
    answer = program.one(without("종로"))
    assert (answer["state"], answer["reasons"]) == ("waiting", ["missing_columns"])
    assert answer["columns"] == ["price"]
    assert ("종로", "01", "5") in rows_of(office, name)


def report_on(office: Office, answer: dict[str, Any]) -> dict[str, Any]:
    """멈춘 조각에서 화면으로만 보는 것."""
    (found,) = [w for w in office.feeds()["waiting"] if w["batch_id"] == answer["batch_id"]]
    report: dict[str, Any] = found["report"]
    return report


#: 고칠 때마다 `receipt`는 모든 행에서 바뀌고, `line`은 앞에 줄이 끼면 밀린다.
FILED = ("firm", "receipt", "line", "name", "amount")


def filed(name: str, receipt: str, lines: list[tuple[str, str | None]], firm: str = "1") -> Piece:
    rows = [(firm, receipt, str(n), one, amount) for n, (one, amount) in enumerate(lines, 1)]
    return Piece(name, FILED, rows, ("firm",), "replace")


def refiled(name: str, *renewed: str) -> dict[str, Any]:
    columns = [{"name": one, "column": one} for one in FILED]
    return into(name, ("firm",), columns=columns, renewed=list(renewed))


def test_a_new_number_on_every_row_is_asked_once(
    office: Office, program: Program, name: str
) -> None:
    lines: list[tuple[str, str | None]] = [(f"계정 {n}", str(n * 10)) for n in range(300)]
    office.start(program, filed(name, "r1", lines))
    # 한 줄을 고치고 앞에 한 줄을 더했는데, 모든 행이 달라진다.
    fixed = [("새 계정", "7"), ("계정 0", "고침"), *lines[1:]]
    second = filed(name, "r2", fixed)
    answer = program.one(second)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
    assert answer["columns"] == []
    report = report_on(office, answer)
    assert (report["deleted"], report["vanished"]) == (300, 1)
    assert report["renewed"] == ["receipt", "line"]

    # 사람이 그런 컬럼이라고 정하면 들어가고, 다음부터 묻지 않는다.
    office.confirm(name, refiled(name, "receipt", "line"))
    assert report_of(program.one(second), "added", "deleted") == (301, 300)
    assert report_of(program.one(filed(name, "r3", fixed[1:])), "added", "deleted") == (300, 301)
    # 행이 빠지거나 내용이 통째로 바뀌면 여전히 멈춘다.
    others: list[tuple[str, str | None]] = [(f"남의 계정 {n}", str(n)) for n in range(300)]
    for changed, vanished in ((fixed[:150], 151), (others, 300)):
        answer = program.one(filed(name, "r4", changed))
        assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
        report = report_on(office, answer)
        assert (report["vanished"], report["renewed"]) == (vanished, [])


def test_only_what_a_person_chose_is_left_out(office: Office, program: Program, name: str) -> None:
    lines: list[tuple[str, str | None]] = [(f"계정 {n}", str(n)) for n in range(300)]
    office.start(program, filed(name, "r1", lines))
    office.confirm(name, refiled(name, "line"))
    answer = program.one(filed(name, "r2", lines))
    assert answer["reasons"] == ["too_many_deleted"]
    assert report_on(office, answer)["renewed"] == ["receipt"]
    # 작은 묶음에서는 모든 값이 우연히 새 번호처럼 보인다. 권하지 않는다.
    small = f"{name}_small"
    many = office.program(small)
    rows = [(str(n), "r1", "1", "이름", str(n)) for n in range(300)]
    office.start(many, Piece(small, FILED, rows, ("firm",), "replace"))
    swapped = [(firm, "r2", "1", "다른 이름", "0") for firm, *_ in rows]
    answer = many.one(Piece(small, FILED, swapped, ("firm",), "replace"))
    assert answer["reasons"] == ["too_many_deleted"]
    assert report_on(office, answer)["renewed"] == []


def test_a_column_that_changed_in_one_group_is_not_suggested(
    office: Office, program: Program, name: str
) -> None:
    def firms(receipt: str, closed: int) -> Piece:
        rows = [
            (str(firm), receipt, "0" if firm == closed else "1", f"계정 {n}", str(n))
            for firm in range(3)
            for n in range(200)
        ]
        return Piece(name, FILED, rows, ("firm",), "replace")

    office.start(program, firms("r1", closed=9))
    report = report_on(office, program.one(firms("r2", closed=2)))
    assert (report["renewed"], report["vanished"]) == (["receipt"], 200)
    # 정한 뒤에도, 한 묶음이 통째로 달라진 것은 묻는다. 얼마나 달라졌는지도 남긴다.
    office.confirm(name, refiled(name, "receipt"))
    answer = program.one(firms("r2", closed=2))
    assert answer["reasons"] == ["too_many_deleted"]
    report = report_on(office, answer)
    assert (report["deleted"], report["vanished"], report["renewed"]) == (600, 200, [])


def test_a_wide_piece_can_be_looked_at(office: Office, program: Program, name: str) -> None:
    columns = ["firm", *[f"c{n}" for n in range(299)]]

    def wide(receipt: str) -> Piece:
        rows = [("1", receipt, *[str(n * m) for m in range(298)]) for n in range(150)]
        return Piece(name, columns, rows, ("firm",), "replace")

    office.start(program, wide("r1"))
    answer = program.one(wide("r2"))
    assert answer["reasons"] == ["too_many_deleted"]
    assert report_on(office, answer)["renewed"] == ["c0"]


def test_what_a_person_accepted_does_not_cover_more(
    office: Office, program: Program, name: str
) -> None:
    lines: list[tuple[str, str | None]] = [(f"계정 {n}", str(n)) for n in range(300)]

    def at(piece: Piece, minutes: int) -> Piece:
        piece.collected_at = moment(minutes)
        return piece

    office.start(program, at(filed(name, "r1", lines), 1000))
    # 접수번호를 빼면 한 행만 바뀐다고 보고 넣기로 했다.
    last = at(filed(name, "r3", [("고침", "0"), *lines[1:]]), 3000)
    answer = program.one(last)
    assert report_on(office, answer)["vanished"] == 1
    office.accept(answer["batch_id"], "too_many_deleted", deleted=300)
    # 그 사이에 표가 달라져, 이제는 모든 행의 내용이 바뀐다.
    others: list[tuple[str, str | None]] = [(f"남의 계정 {n}", str(n)) for n in range(300)]
    between = at(filed(name, "r2", others), 2000)
    answer = program.one(between)
    office.accept(answer["batch_id"], "too_many_deleted", deleted=300)
    assert program.one(between)["state"] == "loaded"
    answer = program.one(last)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
    assert report_on(office, answer)["vanished"] == 300


def test_accepting_one_lost_column_does_not_cover_another(
    office: Office, program: Program, name: str
) -> None:
    def at(minutes: int, line: str | None, amount: str | None) -> Piece:
        rows = [("1", "r1", line, f"계정 {n}", amount) for n in range(5)]
        return Piece(name, FILED, rows, ("firm",), "replace", collected_at=moment(minutes))

    office.start(program, at(1000, None, "1"))
    last = at(3000, None, None)
    answer = program.one(last)
    assert answer["columns"] == ["amount"]
    office.accept(answer["batch_id"], "missing_columns", deleted=5)
    assert report_of(program.one(at(2000, "1", "1")), "added") == (5,)
    answer = program.one(last)
    assert (answer["state"], answer["columns"]) == ("waiting", ["line", "amount"])
    office.accept(answer["batch_id"], "missing_columns", deleted=5)
    assert program.one(last)["state"] == "loaded"


def test_a_hidden_column_keeps_what_was_chosen(office: Office, program: Program, name: str) -> None:
    office.start(program, filed(name, "r1", [("가", "1")]))
    office.confirm(name, refiled(name, "receipt"))
    hide = {"action": "schema.hide", "table": name, "column": "receipt"}
    assert office.server.change(office.device, **hide)[0] == 200
    plan = refiled(name)
    plan["columns"][1]["column"] = None
    office.confirm(name, plan)
    restore = {"action": "column.restore", "table": name, "column": "receipt"}
    office.server.ask("/v1/changes", restore)
    assert office.feed(name)["columns"]["receipt"] == "receipt"
    assert office.feed(name)["renewed"] == ["receipt"]


#: 지어낸 번호다.
NUMBER = "900101-1234567"


def test_an_answer_about_numbers_stays_only_when_the_plan_does(
    office: Office, program: Program, name: str
) -> None:
    other = f"{name}_other"
    office.start(program, filed(name, "r1", [("가", "1")]))
    office.start(office.program(other), filed(other, "r1", [("가", "1")]))
    bad = filed(name, "r1", [("가", NUMBER)])
    assert program.one(bad)["reasons"] == ["numbers_found"]

    def answered(table: str, **answers: dict[str, str]) -> dict[str, Any]:
        columns = [{"name": one, "column": one, **answers.get(one, {})} for one in FILED]
        return into(table, ("firm",), columns=columns)

    def kept(table: str) -> str:
        return ask_db(
            office,
            "SELECT count(e.replacement) FROM catalog.column_entry e"
            f" JOIN catalog.table_entry t USING (table_id) WHERE t.name = '{table}'",
        )

    # 확정이 거절되면 번호의 답도 남지 않는다. 남의 표의 답도 바꾸지 않는다.
    keep = {"replacement": "keep"}
    assert confirm(office, other, answered(name, amount=keep))[0] == 409
    twice = answered(name, amount={"column": "name", **keep})
    assert confirm(office, name, twice)[0] == 400
    half = answered(name, name=keep, amount={"replacement": "resident"})
    assert confirm(office, name, half)[0] == 409
    assert (kept(name), kept(other)) == ("0", "0")
    assert program.one(bad)["reasons"] == ["numbers_found"]

    office.confirm(name, answered(name, amount=keep))
    assert kept(name) == "1"
    assert program.one(bad)["state"] == "loaded"


def test_filling_an_empty_column_loses_nothing(office: Office, program: Program, name: str) -> None:
    lines: list[tuple[str, str | None]] = [(f"계정 {n}", None) for n in range(300)]
    office.start(program, filed(name, "r1", lines))
    filled: list[tuple[str, str | None]] = [(one, str(n)) for n, (one, _) in enumerate(lines)]
    assert report_of(program.one(filed(name, "r1", filled)), "added", "deleted") == (300, 300)


def test_a_column_sent_empty_waits(office: Office, program: Program, name: str) -> None:
    office.start(program, filed(name, "r1", [("가", "1"), ("나", None)]))
    # 일부만 비면 고친 것으로 본다.
    assert report_of(program.one(filed(name, "r1", [("가", None), ("나", "2")])), "added") == (2,)
    blank = filed(name, "r1", [("가", None), ("나", None)])
    answer = program.one(blank)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["missing_columns"])
    assert answer["columns"] == ["amount"]
    assert report_on(office, answer)["blank"] == ["amount"]
    # 비어도 된다고 정한 컬럼은 묻지 않는다. 아예 오지 않으면 묻는다.
    office.confirm(name, refiled(name, "amount"))
    gone = Piece(name, FILED[:4], [("1", "r1", "1", "가")], ("firm",), "replace")
    assert program.one(gone)["reasons"] == ["missing_columns"]
    assert report_of(program.one(blank), "added") == (1,)


def test_columns_left_out_must_be_loaded(office: Office, program: Program, name: str) -> None:
    program.one(filed(name, "r1", [("가", "1")]))
    plan = office.plan(name)
    for change in (
        {"renewed": ["firm"]},
        {"renewed": ["없는 컬럼"]},
        {"renewed": ["receipt"], "mode": "append", "group_by": []},
    ):
        assert confirm(office, name, {**plan, **change})[0] == 400, change
    office.confirm(name, {**plan, "renewed": ["receipt"]})
    assert office.feed(name)["renewed"] == ["receipt"]


def test_values_the_program_does_not_know_wait(office: Office, program: Program, name: str) -> None:
    extra = [f"extra_{n}" for n in range(110)]
    names = [*COLUMNS, *extra]
    filled = ["종로", "01", "5", *["손으로 적음"] * 2, *[""] * 108]
    text = "\n".join([",".join(names), ",".join(filled), "중구,01,7" + "," * 110]) + "\n"
    Load(office.server, text, name, new={one: {"type": "text"} for one in names}).run()
    piece = deals(name, ("종로", "01", "6"), at=hours_from_now(1))
    program.one(piece)
    office.confirm(name, into(name))
    status, _ = office.server.change(
        office.device, action="schema.hide", table=name, column="extra_1"
    )
    assert status == 200
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["missing_columns"])
    # 프로그램이 모르는 컬럼은 화면에서만 본다. 숨긴 컬럼은 이름을 적지 않는다.
    assert answer["columns"] == []
    (waiting,) = [w for w in office.feeds()["waiting"] if w["batch_id"] == answer["batch_id"]]
    assert (waiting["report"]["lost"], waiting["report"]["lost_hidden"]) == (["extra_0"], 1)
    # 잃을 값이 없는 묶음은 그대로 바꾼다.
    other = program.one(deals(name, ("중구", "01", "8"), at=hours_from_now(1)))
    assert report_of(other, "deleted", "added") == (1, 1)


def test_moving_the_data_forgets_what_was_accepted(
    office: Office, program: Program, name: str
) -> None:
    rows = [("종로", "01", str(n)) for n in range(300)]
    office.start(program, deals(name, *rows, at=1))
    piece = deals(name, *rows[:100], at=hours_from_now(1))
    answer = program.one(piece)
    office.accept(answer["batch_id"], "too_many_deleted", deleted=200)
    # 사람이 만든 다른 표로 옮긴다. 넣기로 한 것은 앞의 표를 보고 정한 것이다.
    made = f"{name}_made"
    text = "area,month,price\n" + "".join(f"종로,01,손{n}\n" for n in range(150))
    Load(office.server, text, made, new={one: {"type": "text"} for one in COLUMNS}).run()
    office.confirm(name, into(made))
    answer = program.one(piece)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["too_many_deleted"])
    assert count_rows(office, made) == 150
    office.accept(answer["batch_id"], "too_many_deleted", deleted=150)
    assert report_of(program.one(piece), "added", "deleted") == (100, 150)


def test_a_group_split_over_two_pieces_waits(office: Office, program: Program, name: str) -> None:
    office.start(program, deals(name, ("종로", "00", "5")))
    run = f"{name}_run"
    at = moment(500_000)

    def part(no: int, *rows: Row) -> Piece:
        return deals(name, *rows, run_id=run, piece_no=no, at=at)

    first = part(1, ("종로", "01", "5"), ("종로", "02", "5"))
    assert report_of(program.one(first), "added") == (2,)
    # 앞 조각에 들어 있던 묶음의 나머지다. 그대로 넣으면 앞의 행이 지워진다.
    answer = program.one(part(2, ("종로", "02", "6"), ("종로", "03", "5")))
    assert (answer["state"], answer["reasons"]) == ("waiting", ["group_split"])
    assert report_of(program.one(part(3, ("종로", "03", "5"))), "added") == (1,)
    assert rows_of(office, name)[1:] == [("종로", f"0{n}", "5") for n in (1, 2, 3)]


def test_two_kinds_of_data_in_one_run_do_not_meet(office: Office, name: str) -> None:
    other = f"{name}_other"
    program = office.program(name, other)
    for one in (name, other):
        office.start(program, deals(one, ("종로", "01", "5"), at=1))
    run: dict[str, Any] = {"run_id": f"{name}_run", "at": 5}
    # 표가 다르면 묶음의 값이 같아도 다른 묶음이다.
    for piece_no, one in enumerate((name, other), 1):
        piece = deals(one, ("종로", "01", "6"), piece_no=piece_no, **run)
        assert report_of(program.one(piece), "added", "deleted") == (1, 1)


def test_data_that_starts_to_come_whole_is_asked_again(
    office: Office, program: Program, name: str
) -> None:
    rows = [("종로", "01", "5"), ("종로", "01", "6")]
    office.start(program, Piece(name, COLUMNS, rows, mode="append"))
    # 하던 대로 더하면 보낼 때마다 같은 행이 쌓인다.
    whole = deals(name, *rows)
    answer = program.one(whole)
    assert (answer["state"], answer["reasons"]) == ("waiting", ["mode_changed"])
    assert rows_of(office, name) == rows
    office.confirm(name, into(name))
    assert report_of(program.one(whole), "unchanged", "added") == (2, 0)

    # 통째로 오는 것을 알고 더하기로 골랐으면 다시 묻지 않는다.
    append = into(name, (), mode="append")
    office.confirm(name, append)
    assert report_of(program.one(deals(name, rows[0])), "added") == (1,)
    # 물어 둔 것이 없어도, 보내는 쪽이 통째로 보내는 자료이면 다시 바꾸기로 할 수 있다.
    office.confirm(name, into(name))
    assert report_of(program.one(deals(name, rows[0])), "unchanged", "deleted") == (1, 2)


def test_another_way_of_loading_is_asked_again(office: Office, program: Program, name: str) -> None:
    first = [("종로", "01", "5"), ("종로", "02", "5")]
    office.start(program, deals(name, *first))
    # 바뀐 행만 보내는 자료가 되었다. 묶음마다 바꾸면 나머지 행이 지워진다.
    answer = program.one(deals(name, ("종로", "01", "6"), mode="upsert"))
    assert (answer["state"], answer["reasons"]) == ("waiting", ["mode_changed"])
    # 달을 빼고 묶으면 다른 달의 행까지 지운다.
    answer = program.one(deals(name, ("종로", "01", "6"), keys=("area",)))
    assert (answer["state"], answer["reasons"]) == ("waiting", ["keys_changed"])
    assert answer["columns"] == ["month"]
    assert rows_of(office, name) == first
    # 열쇠를 적은 차례만 다른 것은 같은 것이다.
    answer = program.one(deals(name, ("종로", "01", "6"), keys=("month", "area")))
    assert report_of(answer, "added", "deleted") == (1, 1)

    # 다시 확정하면 그때부터 새 열쇠로 바꾼다.
    program.one(deals(name, ("종로", "01", "7"), keys=("area",)))
    plan = {
        "table": name,
        "mode": "replace",
        "group_by": ["area"],
        "columns": [{"name": one, "column": one} for one in COLUMNS],
    }
    office.confirm(name, plan)
    answer = program.one(deals(name, ("종로", "01", "7"), keys=("area",)))
    assert report_of(answer, "added", "deleted") == (1, 2)


@pytest.mark.parametrize(
    ("change", "where"),
    [
        ({"primary_key": ["area"]}, "tables[0].primary_key"),
        ({"upsert_keys": []}, "tables[0].upsert_keys"),
    ],
)
def test_a_replace_without_groups_is_refused(
    office: Office, program: Program, name: str, change: dict[str, Any], where: str
) -> None:
    for rows in ([("종로", "01", "5")], []):
        answer = program.one(deals(name, *rows, table=change))
        assert (answer["error"]["code"], answer["error"]["where"]) == ("invalid_request", where)
    assert name not in [feed["dataset"] for feed in office.feeds()["feeds"]]


# 확정하기


def test_a_person_cannot_replace_what_was_not_sent_so(
    office: Office, program: Program, name: str
) -> None:
    piece = deals(name, ("종로", "01", "5"), mode="upsert")
    program.one(piece)
    plan = office.plan(name, mode="replace", group_by=list(KEYS))
    for column in plan["new_table"]["columns"]:
        column["is_key"] = False
    assert confirm(office, name, plan) == (409, "conflict")
    assert confirm(office, name, office.plan(name)) == (200, "")


def confirm(office: Office, name: str, plan: dict[str, Any]) -> tuple[int, str]:
    path = f"/v1/feeds/{office.feed(name)['feed_id']}/confirm"
    status, answer = office.server.call(path, plan)
    return status, "" if status == 200 else answer["error"]["code"]


def test_only_fitting_tables_take_groups(office: Office, program: Program, name: str) -> None:
    program.one(deals(name, ("종로", "01", "5")))
    good = office.plan(name)

    def changed(index: int, **settings: Any) -> dict[str, Any]:
        columns = [dict(column) for column in good["new_table"]["columns"]]
        columns[index] |= settings
        return {**good, "new_table": {**good["new_table"], "columns": columns}}

    for bad, code in (
        ({**good, "group_by": []}, "invalid_request"),
        ({**good, "group_by": ["nope"]}, "invalid_request"),
        ({**good, "mode": "append"}, "invalid_request"),
        (changed(1, type="bigint"), "conflict"),
        (changed(2, is_key=True), "conflict"),
        ({**changed(0, replacement="other", sensitivity="L3")}, "conflict"),
    ):
        assert confirm(office, name, bad)[1] == code, bad
    assert confirm(office, name, good) == (200, "")


def test_an_answer_cannot_mask_a_group_column(office: Office, name: str) -> None:
    # 사람이 파일로 만든 표에, 묶음마다 바꾸는 자료를 처음 잇는다.
    text = "area,month,price\nx,01,1\n"
    Load(office.server, text, name, new={one: {"type": "text"} for one in COLUMNS}).run()
    about = {"action": "table.subject", "table": name, "subject": {"answer": "no_column"}}
    office.server.ask("/v1/changes", about)
    program = office.program(name)
    program.one(deals(name, ("종로", "01", "5")))
    columns = [{"name": one, "column": one, "replacement": "inside"} for one in COLUMNS]
    assert confirm(office, name, into(name, columns=columns)) == (409, "conflict")
    for one in columns[:2]:
        one["replacement"] = "keep"
    office.confirm(name, into(name, columns=columns))
    assert program.one(deals(name, ("종로", "01", "5")))["state"] == "loaded"


def test_a_replaced_table_takes_one_kind_of_data(office: Office, name: str) -> None:
    other = f"{name}_other"
    program = office.program(name, other)
    office.start(program, deals(name, ("종로", "01", "5")))
    into = {
        "table": name,
        "mode": "append",
        "group_by": [],
        "columns": [{"name": one, "column": one} for one in COLUMNS],
    }
    program.one(Piece(other, COLUMNS, [("a", "b", "c")], mode="append", target=name))
    assert confirm(office, other, into) == (409, "conflict")

    # 다른 자료가 이미 넣고 있는 표도 묶음마다 바꾸지 않는다.
    shared = f"{name}_shared"
    program = office.program(shared)
    office.start(program, Piece(shared, COLUMNS, [("a", "b", "c")], mode="append"))
    late = f"{name}_late"
    program.one(deals(late, ("종로", "01", "5"), target=shared))
    plan = {**into, "table": shared, "mode": "replace", "group_by": list(KEYS)}
    assert confirm(office, late, plan) == (409, "conflict")
    # 넣던 자료를 다른 표로 옮겨도, 이미 넣은 행이 남아 있다.
    moved = f"{name}_moved"
    text = "area,month,price\nx,01,1\n"
    Load(office.server, text, moved, new={one: {"type": "text"} for one in COLUMNS}).run()
    assert confirm(office, shared, {**into, "table": moved}) == (200, "")
    assert confirm(office, late, plan) == (409, "conflict")


def test_an_existing_table_is_replaced_by_group(
    office: Office, program: Program, name: str
) -> None:
    keyless = {"jiyeok": {"type": "text"}, "dal": {"type": "text"}, "geumaek": {"type": "bigint"}}
    text = "지역,달,금액\n종로,01,5\n종로,02,6\n"
    Load(office.server, text, name, new=keyless).run()
    piece = deals(name, ("종로", "01", "7"), at=hours_from_now(1))
    program.one(piece)
    plan = {
        "table": name,
        "mode": "replace",
        "group_by": ["month", "area"],
        "columns": [
            {"name": "area", "column": "jiyeok"},
            {"name": "month", "column": "dal"},
            {"name": "price", "column": "geumaek"},
        ],
    }
    assert confirm(office, name, plan) == (200, "")
    answer = program.one(piece)
    assert report_of(answer, "added", "deleted") == (1, 1)
    select = {"table": name, "select": ["jiyeok", "dal", "geumaek"]}
    rows = office.server.rows(**select)
    assert sorted(rows) == [["종로", "01", "7"], ["종로", "02", "6"]]
    assert undo(office, answer) == 200
    assert sorted(office.server.rows(**select)) == [["종로", "01", "5"], ["종로", "02", "6"]]


def test_no_other_table_points_to_groups(office: Office, program: Program, name: str) -> None:
    office.start(program, deals(name, ("종로", "01", "5")))
    child = f"{name}_memo"
    new: dict[str, dict[str, Any]] = {
        "id": {"type": "text", "is_key": True},
        "deal": {"type": "bigint"},
    }
    Load(office.server, "id,deal\n1,1\n", child, new=new).run()
    relation = {"action": "column.relation", "table": child, "column": "deal", "to_table": name}
    # 행의 번호는 바꿀 때마다 달라진다.
    status, answer = office.server.call("/v1/changes", relation)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    office.confirm(name, into(name, (), mode="append"))
    assert office.server.call("/v1/changes", relation)[0] == 200
    assert confirm(office, name, into(name)) == (409, "conflict")


def test_the_same_number_written_another_way_is_the_same(
    office: Office, program: Program, name: str
) -> None:
    numbers = {"price": {"type": "numeric"}}
    first = deals(name, ("종로", "01", "5"), ("종로", "01", "0.50"), types=numbers)
    office.start(program, first)
    again = deals(name, ("종로", "01", "5.0"), ("종로", "01", "0.5"), types=numbers)
    assert report_of(program.one(again), "unchanged", "added", "deleted") == (2, 0, 0)


def test_many_rows_go_in_while_another_load_is_checked(
    office: Office, program: Program, name: str
) -> None:
    rows = [(f"구{n % 300}", "01", str(n)) for n in range(3000)]
    office.start(program, deals(name, ("종로", "01", "5")))
    # 다른 큰 것을 검사하는 동안에는 행의 수를 어림하지 못한다.
    hold = (
        "BEGIN; LOCK TABLE load.staged_row IN SHARE UPDATE EXCLUSIVE MODE;"
        " SELECT pg_sleep(4); COMMIT"
    )
    other = threading.Thread(target=ask_db, args=(office, hold))
    other.start()
    for counts in ((3000, 0), (0, 3000)):
        assert report_of(program.one(deals(name, *rows)), "added", "unchanged") == counts
    other.join()


def test_columns_that_make_groups_stay_as_they_are(
    office: Office, program: Program, name: str
) -> None:
    office.start(program, deals(name, ("종로", "01", "5")))
    for change in (
        {"action": "column.type", "column": "month", "type": "bigint"},
        {"action": "column.replacement", "column": "area", "replacement": "other"},
    ):
        status, answer = office.server.call("/v1/changes", {"table": name, **change})
        assert (status, answer["error"]["code"]) == (409, "conflict"), change
    status, _ = office.server.change(office.device, action="schema.hide", table=name, column="area")
    assert status == 409
    # 이름은 바꿔도 된다. 값의 컬럼은 그대로 바꿀 수 있다.
    for change in (
        {"action": "column.rename", "column": "area", "to": "gu"},
        {"action": "table.rename", "to": f"{name}_now"},
    ):
        office.server.ask("/v1/changes", {"table": name, **change})
    office.server.ask(
        "/v1/changes",
        {"action": "column.type", "table": f"{name}_now", "column": "price", "type": "bigint"},
    )
    answer = program.one(deals(name, ("종로", "01", "6")))
    assert report_of(answer, "added", "deleted") == (1, 1)
    assert office.server.rows(table=f"{name}_now", select=["gu", "price"]) == [["종로", "6"]]


# 가린 번호


def test_originals_follow_the_newest_rows(office: Office, program: Program, name: str) -> None:
    def piece(*prices: str) -> Piece:
        return deals(name, *[("종로", "01", price) for price in prices])

    first = piece("900101-1234567")
    program.one(first)
    plan = office.plan(name)
    plan["new_table"]["subject"] = {"answer": "no_column"}
    plan["new_table"]["columns"][2] |= {"replacement": "resident", "sensitivity": "L3"}
    office.confirm(name, plan)
    answers = [program.one(first)]
    # 가린 글은 같아도 원래 값이 다르다.
    answers.append(program.one(piece("910202-2345678")))
    assert report_of(answers[-1], "unchanged", "added") == (1, 0)
    answers.append(program.one(piece("920303-1456789", "930404-2345671")))
    assert report_of(answers[-1], "unchanged", "added") == (1, 1)
    # 행마다 원래 값을 어느 조각에서 보일 것인가.
    question = (
        "SELECT string_agg(found.batch_id::text, ' ') FROM (SELECT DISTINCT ON (t._row_ref)"
        f" v.batch_id FROM business.{name} t JOIN load.sealed_value v ON v.row_ref = t._row_ref"
        " JOIN load.batch b ON b.batch_id = v.batch_id"
        " ORDER BY t._row_ref, b.load_order DESC) found"
    )
    one, two, three = (str(answer["batch_id"]) for answer in answers)
    assert ask_db(office, question) == f"{three} {three}"
    assert undo(office, answers[2]) == 200
    assert ask_db(office, question) == two
    assert undo(office, answers[1]) == 200
    assert ask_db(office, question) == one
