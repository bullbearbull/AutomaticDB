"""주민등록번호 같은 번호를 가려 두고, 기기로 확인한 사람에게만 원래 값을 보인다.

여기의 번호는 모두 지어낸 것이다.
"""

from __future__ import annotations

import re
import stat
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest

from automaticdb.loading.numbers import hide_inside, look, propose
from automaticdb.loading.sealing import (
    BatchOpener,
    BatchSeal,
    CannotOpen,
    PartBox,
    new_private_key,
    open_answer,
    part_key,
    public_part,
    seal_answer,
)
from tests.conftest import KEEPER, WEB, Server, as_account, read_stopped
from tests.device import Device
from tests.loading import Load

RESIDENT = "900101-1234567"
SECOND = "851231-2345678"
CARD = "4111-1111-1111-1111"
PEOPLE = (
    "사번,이름,주민등록번호,메모\n"
    f"7,홍길동,{RESIDENT},카드는 {CARD}입니다\n"
    f"8,김철수,{SECOND},없음\n"
)
#: 메모의 번호는 사람이 답해야 한다.
ANSWERED: dict[str, dict[str, Any]] = {
    "sabeon": {"is_key": True},
    "memo": {"replacement": "inside"},
}


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        (RESIDENT, "[주민등록번호]"),
        ("9001011234567", "[주민등록번호]"),
        ("900101 - 5234567", "[외국인등록번호]"),
        ("900101-1******", "[주민등록번호]"),
        (f"본인({RESIDENT}) 확인", "본인([주민등록번호]) 확인"),
        (f"카드 {CARD}", "카드 [카드번호]"),
        ("4111111111111111", "[카드번호]"),
        ("면허 11-20-123456-78", "면허 [운전면허번호]"),
        # 비슷하지만 아닌 것.
        ("901301-1234567", "901301-1234567"),
        ("4111-1111-1111-1112", "4111-1111-1111-1112"),
        ("010-1234-5678", "010-1234-5678"),
        ("2026-12-25 10:20:30", "2026-12-25 10:20:30"),
        ("1900101123456789", "1900101123456789"),
    ],
)
def test_numbers_are_found_by_shape(text: str, hidden: str) -> None:
    assert hide_inside(text) == hidden


def test_a_whole_cell_and_a_part_of_it_are_told_apart() -> None:
    assert [look(RESIDENT), look(f"번호 {RESIDENT}"), look("홍길동")] == ["whole", "inside", None]
    assert [propose(t) for t in ("주민 등록 번호", "여권번호", "카드 번호", "이름")] == [
        "resident",
        "passport",
        "card",
        None,
    ]


def test_only_the_private_key_opens() -> None:
    private = new_private_key()
    seal = BatchSeal(public_part(private))
    sealed = seal.seal(RESIDENT)
    assert RESIDENT.encode() not in sealed + seal.wrapped
    assert sealed == seal.seal(RESIDENT) != BatchSeal(public_part(private)).seal(RESIDENT)
    assert BatchOpener(seal.wrapped, private).open(sealed) == RESIDENT
    with pytest.raises(CannotOpen):
        BatchOpener(seal.wrapped, new_private_key())
    with pytest.raises(CannotOpen):
        BatchOpener(seal.wrapped, private).open(sealed[:-1] + b"x")
    # 묶음의 열쇠와 답은 서로 바꿔 쓸 수 없다.
    with pytest.raises(CannotOpen):
        open_answer(seal.wrapped, private)
    assert open_answer(seal_answer("[]", public_part(private)), private) == "[]"


def test_a_part_opens_only_in_its_place() -> None:
    key = part_key("adb_one")
    closed = PartBox(key, 1, 2).close(RESIDENT.encode())
    assert RESIDENT.encode() not in closed
    assert closed != PartBox(key, 1, 2).close(RESIDENT.encode())
    assert PartBox(key, 1, 2).open(closed) == RESIDENT.encode()
    for other in (PartBox(part_key("adb_two"), 1, 2), PartBox(key, 1, 3), PartBox(key, 2, 2)):
        with pytest.raises(CannotOpen):
            other.open(closed)


@pytest.fixture(scope="module")
def people(new_server: Callable[[], Server]) -> tuple[Server, Device]:
    """사람의 번호가 든 표 하나를 넣은 서버."""
    one = new_server()
    one.start()
    device = one.register()
    load = Load(
        one,
        PEOPLE,
        "people",
        new={"sabeon": {"is_key": True}},
        subject={"answer": "column", "column": "sabeon"},
    )
    seen = load.inspect()
    assert RESIDENT not in str(seen) and CARD not in str(seen)
    assert [(c["replacement"], c["numbers"]) for c in seen["columns"]] == [
        (None, {"whole": 0, "inside": 0}),
        (None, {"whole": 0, "inside": 0}),
        ("resident", {"whole": 2, "inside": 0}),
        (None, {"whole": 0, "inside": 1}),
    ]
    assert load.open()[0] == 200
    status, answer = load.send()
    assert (status, answer["error"]["where"]) == (409, "memo")
    load.new = ANSWERED
    load.run()
    return one, device


def reveal(
    server: Server, device: Device, column: str, *keys: str, table: str = "people"
) -> tuple[int, dict[str, Any]]:
    return server.change(
        device, action="number.reveal", table=table, column=column, rows=[[key] for key in keys]
    )


def test_the_table_shows_only_what_is_hidden(people: tuple[Server, Device]) -> None:
    server, _ = people
    assert server.rows(table="people") == [
        ["7", "홍길동", "[주민등록번호]", "카드는 [카드번호]입니다"],
        ["8", "김철수", "[주민등록번호]", "없음"],
    ]
    columns = {c["name"]: c for c in server.ask("/v1/tables/people")["columns"]}
    assert columns["jumindeungrokbeonho"]["sensitivity"] == "L3"
    assert columns["jumindeungrokbeonho"]["replacement"] == "resident"


def test_a_confirmed_person_sees_the_original(people: tuple[Server, Device]) -> None:
    server, device = people
    status, answer = reveal(server, device, "jumindeungrokbeonho", "8", "7")
    assert (status, answer["data"]["values"]) == (200, [SECOND, RESIDENT])
    # 가린 것이 없던 행은 빈 값이다.
    _, answer = reveal(server, device, "memo", "7", "8")
    assert answer["data"]["values"] == [f"카드는 {CARD}입니다", None]


@pytest.mark.parametrize(
    ("column", "keys", "code"),
    [
        ("ireum", ("7",), "column_not_available"),
        ("nothing", ("7",), "column_not_available"),
        ("memo", ("99",), "conflict"),
        ("memo", ("x",), "conflict"),
        ("memo", ("7", "99"), "conflict"),
    ],
)
def test_nothing_else_can_be_revealed(
    people: tuple[Server, Device], column: str, keys: tuple[str, ...], code: str
) -> None:
    server, device = people
    _, answer = reveal(server, device, column, *keys)
    assert answer["error"]["code"] == code


def test_the_original_is_nowhere_in_the_clear(people: tuple[Server, Device]) -> None:
    server, device = people
    reveal(server, device, "jumindeungrokbeonho", "7")
    # DB의 파일과 로그를 모두 뒤진다. 검사 지점까지 써야 파일에 남는 것을 볼 수 있다.
    code = """
import sys, pathlib
words = [w.encode() for w in sys.argv[2:]]
for path in pathlib.Path(sys.argv[1]).rglob("*"):
    if path.is_file():
        text = path.read_bytes()
        for word in words:
            if word in text:
                print(path)
"""
    words = [RESIDENT, SECOND, CARD, "홍길동"]
    found = subprocess.run(
        [sys.executable, "-c", code, str(server.home), *words],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    named = subprocess.run(
        [sys.executable, "-c", code, str(server.home), *words[:3]],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert found, "가리지 않는 이름은 파일에 있어야 뒤진 것을 믿을 수 있다"
    assert named == []
    assert RESIDENT not in server.output.read_text()


def test_the_job_keeps_no_original(people: tuple[Server, Device]) -> None:
    server, device = people
    reveal(server, device, "jumindeungrokbeonho", "7")
    jobs = as_account(
        server, KEEPER, "access_writer", "SELECT string_agg(j::text, ' ') FROM access.job j"
    )
    assert "number.reveal" in jobs.stdout, jobs.stderr
    assert RESIDENT not in jobs.stdout


def test_the_web_cannot_open_by_itself(people: tuple[Server, Device]) -> None:
    server, _ = people
    [file] = (server.home / "keys").iterdir()
    assert stat.S_IMODE(file.stat().st_mode) == 0o400
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    assert file.owner() == KEEPER
    for role in ("internal_reader", "web_state"):
        answer = as_account(server, WEB, role, "SELECT sealed FROM load.sealed_value")
        assert "InsufficientPrivilege" in answer.stderr


def test_a_later_file_replaces_the_number_and_undo_brings_it_back(
    people: tuple[Server, Device],
) -> None:
    server, device = people
    third = "770707-1111111"
    text = f"사번,이름,주민등록번호,메모\n9,이영희,{SECOND},\n"
    Load(server, text, "people").run()
    change = Load(server, f"사번,주민등록번호\n9,{third}\n", "people", mode="upsert")
    change.run()
    assert reveal(server, device, "jumindeungrokbeonho", "9")[1]["data"]["values"] == [third]
    assert change.undo()[0] == 200
    assert reveal(server, device, "jumindeungrokbeonho", "9")[1]["data"]["values"] == [SECOND]
    # 비운 것은 비운 것이다. 옛 값이 다시 나오지 않는다.
    Load(server, "사번,주민등록번호\n9,\n", "people", mode="upsert").run()
    assert server.rows(table="people", select=["jumindeungrokbeonho"])[2] == [None]
    assert reveal(server, device, "jumindeungrokbeonho", "9")[1]["data"]["values"] == [None]


def test_a_hidden_value_sent_back_keeps_the_original(people: tuple[Server, Device]) -> None:
    server, device = people
    subject = {"answer": "column", "column": "sabeon"}
    text = f"사번,이름,주민등록번호\n1,가,{RESIDENT}\n2,나,{SECOND}\n"
    Load(server, text, "edited", new={"sabeon": {"is_key": True}}, subject=subject).run()

    def originals() -> list[str]:
        answer = reveal(server, device, "jumindeungrokbeonho", "1", "2", table="edited")[1]
        values: list[str] = answer["data"]["values"]
        return values

    # 조회한 표에서 이름만 고쳐 다시 올린 것.
    hidden = "사번,이름,주민등록번호\n1,고침,[주민등록번호]\n2,나,[주민등록번호]\n"
    load = Load(server, hidden, "edited", mode="upsert")
    report = load.run()
    assert (report["changed"], report["unchanged"]) == (1, 1)
    assert originals() == [RESIDENT, SECOND]
    assert load.undo()[0] == 200
    assert originals() == [RESIDENT, SECOND]


def test_a_title_cannot_hold_a_number(people: tuple[Server, Device]) -> None:
    server, _ = people
    load = Load(server, "번호,이름\n1,가\n", "headless", new={"beonho": {"is_key": True}})
    plan = load.plan()
    plan["columns"][1]["title"] = RESIDENT
    status, answer = server.call("/v1/loads", plan)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    assert RESIDENT not in str(answer)


def test_a_number_in_an_unanswered_column_stops_the_file(people: tuple[Server, Device]) -> None:
    server, device = people
    Load(server, "번호,비고\n1,아무 말\n", "remarks", new={"beonho": {"is_key": True}}).run()
    load = Load(server, f"번호,비고\n50,말\n51,번호는 {RESIDENT}\n", "remarks")
    assert load.open()[0] == 200
    status, answer = load.send()
    assert (status, answer["error"]["where"]) == (409, "bigo")
    assert "3번째 줄" in answer["error"]["message"]
    assert RESIDENT not in str(answer)
    change = {"action": "column.replacement", "table": "remarks", "column": "bigo"}
    # 개인정보가 생기므로 누구의 정보인지부터 답한다.
    status, answer = server.call("/v1/changes", {**change, "replacement": "inside"})
    assert (status, answer["error"]["code"]) == (409, "conflict")
    subject = {"answer": "column", "column": "beonho"}
    server.ask("/v1/changes", {"action": "table.subject", "table": "remarks", "subject": subject})
    server.ask("/v1/changes", {**change, "replacement": "inside"})
    load.run()
    assert server.rows(table="remarks")[1:] == [["50", "말"], ["51", "번호는 [주민등록번호]"]]
    _, answer = reveal(server, device, "bigo", "51", table="remarks")
    assert answer["data"]["values"] == [f"번호는 {RESIDENT}"]


def test_undoing_an_older_file_waits_for_a_newer_number(people: tuple[Server, Device]) -> None:
    server, _ = people
    subject = {"answer": "column", "column": "sabeon"}
    text = f"사번,주민등록번호\n1,{RESIDENT}\n"
    first = Load(server, text, "twice", new={"sabeon": {"is_key": True}}, subject=subject)
    first.run()
    second = Load(server, text.replace(RESIDENT, SECOND), "twice", mode="upsert")
    # 가린 글자는 같아서 바뀐 행으로 세지 않지만, 원래 값은 새것이다.
    assert second.run()["unchanged"] == 1
    assert first.undo()[1]["error"]["code"] == "conflict"
    assert second.undo()[0] == 200
    assert first.undo()[0] == 200


def test_the_number_loaded_last_is_shown(people: tuple[Server, Device]) -> None:
    server, device = people
    subject = {"answer": "column", "column": "sabeon"}
    text = f"사번,이름,주민등록번호\n1,가,{RESIDENT}\n"
    Load(server, text, "order", new={"sabeon": {"is_key": True}}, subject=subject).run()
    early = Load(server, text.replace(RESIDENT, "770707-1111111"), "order", mode="upsert")
    assert early.open()[0] == 200
    late = Load(server, text.replace(RESIDENT, SECOND), "order", mode="upsert")
    late.run()
    # 먼저 받아 둔 것을 나중에 넣는다.
    assert early.send()[0] == 200
    assert early.finish()[0] == 200

    def original() -> list[str]:
        answer = reveal(server, device, "jumindeungrokbeonho", "1", table="order")[1]
        values: list[str] = answer["data"]["values"]
        return values

    assert original() == ["770707-1111111"]
    # 번호가 없는 다음 파일은 앞의 번호를 건드리지 않고, 바로 되돌릴 수 있다.
    name = Load(server, "사번,이름\n1,나\n", "order", mode="upsert")
    name.run()
    assert original() == ["770707-1111111"]
    assert name.undo()[0] == 200
    assert early.undo()[0] == 200
    assert original() == [SECOND]


def test_a_hidden_number_cannot_be_a_key(people: tuple[Server, Device]) -> None:
    server, _ = people
    load = Load(server, f"주민등록번호,값\n{RESIDENT},1\n", "by_number")
    load.new = {"jumindeungrokbeonho": {"is_key": True}}
    status, answer = load.open()
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    assert "키로 사용할 수 없습니다" in answer["error"]["message"]


def test_a_lost_key_stops_new_numbers_until_it_is_restored(
    new_server: Callable[[], Server],
) -> None:
    server = new_server()
    server.start()
    device = server.register()
    subject = {"answer": "no_column"}
    first = Load(server, PEOPLE, "people", new=ANSWERED, subject=subject)
    first.run()
    assert server.ask("/v1/number-key")["number_key"]["shown_at"] is None
    shown = server.command("number-key")
    assert shown.returncode == 0, shown.stderr
    text = re.search(r"[A-Z2-7]{4}(-[A-Z2-7]{4})+", shown.stdout)
    assert text is not None
    assert server.ask("/v1/number-key")["number_key"]["shown_at"] is not None

    [file] = (server.home / "keys").glob("*.key")
    server.stop()
    file.unlink()
    server.start()
    server.log_in(device)
    # 잃은 것을 새것으로 몰래 바꾸지 않는다.
    assert list((server.home / "keys").glob("*.key")) == []
    status, answer = reveal(server, device, "jumindeungrokbeonho", "7")
    assert status == 409, answer
    second = Load(server, PEOPLE.replace("홍길동", "홍길순"), "people", mode="upsert")
    assert second.open()[0] == 409
    # 번호가 없는 표는 그대로 받는다.
    Load(server, "값\n1\n", "plain", new={}).run()

    def restore(text: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                *(sys.executable, "-m", "automaticdb", "number-key", "--restore"),
                *("--home", str(server.home)),
            ],
            input=text,
            capture_output=True,
            text=True,
            check=False,
        )

    assert restore("ABCD-" * 13).returncode == 1
    # 한글 자판인 채로 친 것.
    assert "이 데이터의 암호화 키가 아닙니다" in restore("ㅁㅠㅊㅇ-" * 13).stderr
    done = restore(text[0].lower().replace("-", " ") + "\n")
    assert done.returncode == 0, done.stderr
    status, answer = reveal(server, device, "jumindeungrokbeonho", "7")
    assert (status, answer["data"]["values"]) == (200, [RESIDENT])
    second.run()
    server.stop()
    # 누가 무엇을 봤는지는 남고, 본 값은 남지 않는다.
    kept = read_stopped(server, "SELECT what || detail AS line FROM access.grant_history")
    [seen] = [line for line in kept if "number.reveal" in line]
    assert "jumindeungrokbeonho" in seen
    assert RESIDENT not in str(kept)
