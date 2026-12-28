"""되돌리기 어려운 변경에 필요한 기기의 수."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from automaticdb import dbsetup
from automaticdb.layout import find_layout
from automaticdb.postgres import ACCESS_ROLE, find_binaries
from tests.conftest import DEDICATED, KEEPER, Server, as_account, read_stopped
from tests.device import Device

ISSUE = {"action": "token.issue", "label": "x", "abilities": ["data:read"], "all_tables": True}
LOAD_ONLY = {**ISSUE, "abilities": ["data:load"], "all_tables": False, "tables": ["orders"]}
REFUSE_SYNCED = {"action": "login_policy.set", "synced_devices": "restricted"}


def _set(server: Server, device: Device, count: Any) -> tuple[int, dict[str, Any]]:
    return server.change(device, action="change_devices.set", devices=count)


def _needed(server: Server) -> int:
    count: int = server.ask("/v1/admin/settings")["login_policy"]["devices_for_change"]
    assert server.ask("/v1/admin/devices")["devices_for_change"] == count
    return count


def _refused(answer: tuple[int, dict[str, Any]], count: int) -> dict[str, Any]:
    """기기가 모자라 거절한 답. 있어야 하는 수를 알려 주는지 본다."""
    status, body = answer
    error: dict[str, Any] = body["error"]
    assert (status, error["code"]) == (409, "conflict"), body
    assert f"{count}개 이상" in error["message"]
    return error


def _notes(server: Server) -> list[str]:
    status, answer = server.call("/v1/session")
    assert status == 200
    return [item["code"] for item in answer["notes"]]


def test_one_device_is_enough_at_first(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    only = server.register()
    assert _needed(server) == 1
    assert _notes(server) == ["one_device"]
    assert server.change(only, **ISSUE)[0] == 200
    # 하나로 되는 것은 변경이다. 하나뿐인 기기를 지우면 들어올 수 없으므로 그것은 막는다.
    [device] = server.ask("/v1/admin/devices")["devices"]
    status, answer = server.change(only, action="device.remove", device_id=device["device_id"])
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert "남지 않습니다" in answer["error"]["message"]
    # 동기화되는 패스키를 막는 데에도 정한 수만큼만 있으면 된다.
    assert server.change(only, **REFUSE_SYNCED)[0] == 200


def test_a_change_waits_for_enough_devices(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first, second = server.register(), Device(server.origin)
    # 가진 것보다 많은 수로 올리면 스스로 되돌릴 수 없으므로 거절한다.
    _refused(_set(server, first, 2), 2)
    assert _needed(server) == 1
    assert server.add_device(first, second)[0] == 200
    assert _notes(server) == []
    assert _set(server, first, 2)[0] == 200
    assert _needed(server) == 2
    assert "1개에서 2개로" in server.output.read_text()
    _refused(_set(server, first, 3), 3)
    assert server.change(second, **ISSUE)[0] == 200

    ids = [d["device_id"] for d in server.ask("/v1/admin/devices")["devices"]]
    assert server.change(first, action="device.remove", device_id=ids[1])[0] == 200
    assert _notes(server) == ["more_devices_needed"]
    # 하나만 남으면 바꾸지 못한다. 이 수를 낮추는 것도 화면에서는 되지 않는다.
    for change in (
        ISSUE,
        REFUSE_SYNCED,
        {"action": "schema.hide", "table": "orders"},
        {"action": "change_devices.set", "devices": 1},
        {"action": "change_devices.set", "devices": 2},
    ):
        error = _refused(server.change(first, **change), 2)
        assert "change-devices" in error["what_to_do"]
    # 기기를 더하는 일은 하나로 되고, 그러면 다시 바꿀 수 있다.
    assert server.add_device(first, Device(server.origin))[0] == 200
    assert _set(server, first, 1)[0] == 200
    assert _needed(server) == 1


def test_every_lost_device_can_be_removed(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first = server.register()
    for _ in range(2):
        assert server.add_device(first, Device(server.origin))[0] == 200
    assert _set(server, first, 3)[0] == 200
    # 둘을 함께 잃었다. 정한 수보다 적어져도, 잃은 기기로 들어오지 못하게 모두 지울 수 있다.
    kept, *lost = [d["device_id"] for d in server.ask("/v1/admin/devices")["devices"]]
    for device_id in lost:
        assert server.change(first, action="device.remove", device_id=device_id)[0] == 200
    status, answer = server.change(first, action="device.remove", device_id=kept)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert "남지 않습니다" in answer["error"]["message"]
    _refused(server.change(first, **ISSUE), 3)


@pytest.mark.parametrize("count", [0, -1, 21, "2", 1.5, None, True])
def test_odd_numbers_are_refused(server: Server, count: Any) -> None:
    body = {"change": {"action": "change_devices.set", "devices": count}}
    status, answer = server.call("/v1/admin/confirmations", body)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


def test_lowering_needs_the_device_itself(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first = server.register()
    assert server.add_device(first, Device(server.origin))[0] == 200
    status, issued = server.change(first, **LOAD_ONLY)
    assert status == 200, issued
    assert _set(server, first, 2)[0] == 200
    body = {"change": {"action": "change_devices.set", "devices": 1}}

    # 훔친 로그인만으로는 적어 두기까지만 된다. 기기의 서명이 없으면 바뀌지 않는다.
    asked = server.ask("/v1/admin/confirmations", body)
    path = f"/v1/admin/confirmations/{asked['confirmation_id']}"
    stranger = Device(server.origin, handle=first.handle)
    status, answer = server.call(path, {"credential": stranger.sign(asked["options"])})
    assert (status, answer["error"]["code"]) == (403, "not_confirmed")
    # 토큰으로는 묻지도 못한다.
    token = {"Authorization": f"Bearer {issued['data']['token']}"}
    for where, sent in (("/v1/admin/confirmations", body), ("/v1/admin/settings", None)):
        status, answer, _ = server.send(where, sent, token)
        assert (status, answer["error"]["code"]) == (403, "out_of_scope")
    assert _needed(server) == 2

    # 설정을 다룰 권한이 없는 사람은 자기 기기로 확인해도 바꾸지 못한다.
    server.stop()
    change = "UPDATE access.account SET role = 'editor' RETURNING role"
    assert read_stopped(server, change) == ["editor"]
    server.start()
    status, answer = server.change(first, action="change_devices.set", devices=1)
    assert (status, answer["error"]["code"]) == (403, "out_of_scope")
    assert server.ask("/v1/admin/devices")["devices_for_change"] == 2


def test_devices_that_will_end_do_not_count(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    key = server.register()
    assert server.add_device(key, Device(server.origin, synced=True))[0] == 200
    assert server.change(key, **REFUSE_SYNCED)[0] == 200
    policy = server.ask("/v1/admin/settings")
    assert (policy["usable_devices"], policy["lasting_devices"]) == (2, 1)
    # 지금은 둘 다 쓸 수 있지만, 14일 뒤에는 하나만 남아 되돌릴 수 없게 된다.
    _refused(_set(server, key, 2), 2)
    assert server.add_device(key, Device(server.origin))[0] == 200
    assert _set(server, key, 2)[0] == 200
    # 이 수를 바꿔도 패스키를 막은 때는 그대로다. 달라지면 남은 날이 늘어난다.
    after = server.ask("/v1/admin/settings")["login_policy"]
    assert after["changed_at"] == policy["login_policy"]["changed_at"]


def _ask_db(server: Server, question: str) -> str:
    done = as_account(server, KEEPER, ACCESS_ROLE, question)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _saved(server: Server) -> str:
    return _ask_db(server, "SELECT devices_for_change FROM access.login_policy")


def test_the_command_only_lowers(new_server: Callable[[], Server]) -> None:
    server = new_server()
    assert server.command("change-devices", "1").returncode == 1
    server.start()
    first = server.register()
    for _ in range(2):
        assert server.add_device(first, Device(server.origin))[0] == 200
    assert _set(server, first, 3)[0] == 200
    assert "3개" in server.command("change-devices").stdout
    for wrong in ("4", "0", "-1", "x", ""):
        answer = server.command("change-devices", wrong)
        assert answer.returncode != 0, wrong
        assert "Traceback" not in answer.stderr, wrong
    assert server.command("change-devices", "3").returncode == 0
    assert _saved(server) == "3"
    lowered = server.command("change-devices", "2")
    assert lowered.returncode == 0, lowered.stderr
    assert "3개에서 2개로" in lowered.stderr
    assert _needed(server) == 2
    server.stop()
    written = read_stopped(
        server,
        "SELECT coalesce(account_id::text, '-') || ' ' || (detail ->> 'before') || ' '"
        " || (detail ->> 'devices') AS line FROM access.grant_history"
        " WHERE what = 'change_devices.set' ORDER BY history_id",
    )
    # 화면에서 한 일에는 사람이, 이 PC의 명령이 한 일에는 빈칸이 남는다.
    assert written == ["1 1 3", "- 3 2"]


def test_the_command_waits_for_a_change_in_progress(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    _ask_db(server, "UPDATE access.login_policy SET devices_for_change = 3")
    # 화면에서 1로 바꾸는 일이 아직 끝나지 않았다. 명령이 기다리기 시작하면 끝난다.
    hold = """
        DO $$ BEGIN
            UPDATE access.login_policy SET devices_for_change = 1;
            FOR i IN 1..400 LOOP
                EXIT WHEN EXISTS (SELECT FROM pg_locks WHERE NOT granted);
                PERFORM pg_sleep(0.05);
            END LOOP;
        END $$
    """
    other = threading.Thread(target=_ask_db, args=(server, hold))
    other.start()
    look = (
        "SELECT count(*) FROM pg_locks WHERE relation = 'access.login_policy'::regclass"
        " AND mode = 'RowExclusiveLock'"
    )
    deadline = time.monotonic() + 20
    while _ask_db(server, look) == "0":
        assert time.monotonic() < deadline
    # 예전 수를 보고 2로 "낮추면" 1을 올리는 일이 된다.
    answer = server.command("change-devices", "2")
    other.join()
    assert answer.returncode == 1, answer.stderr
    assert "지금은 1개입니다" in answer.stderr
    assert _saved(server) == "1"


def test_the_command_asks_to_restart_after_an_update(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    server.stop()
    # 프로그램만 새것이고 DB는 아직 이 수를 모른다.
    read_stopped(server, "ALTER TABLE access.login_policy DROP COLUMN devices_for_change")
    server.start()
    answer = server.command("change-devices")
    assert answer.returncode == 1
    assert "다시 시작하지 않았습니다" in answer.stderr
    assert "Traceback" not in answer.stderr


@pytest.mark.skipif(DEDICATED, reason="예전 폴더를 시험하는 계정으로 만들어서, 전용 계정이 못 쓴다")
@pytest.mark.parametrize(("used", "kept"), [(True, "2"), (False, "1")])
def test_an_older_folder_keeps_its_number(
    new_server: Callable[[], Server], monkeypatch: pytest.MonkeyPatch, used: bool, kept: str
) -> None:
    server = new_server()
    layout = find_layout(server.home)
    layout.private.mkdir(parents=True, mode=0o700)
    every = dbsetup.find_migrations()
    older = {name: text for name, text in every.items() if name < "0007"}
    with monkeypatch.context() as old:
        old.setattr(dbsetup, "find_migrations", lambda: older)
        dbsetup.prepare(layout, find_binaries())
    if used:
        person = (
            "INSERT INTO access.account (handle, name, role)"
            " VALUES (decode(repeat('ab', 32), 'hex'), '김관리', 'admin') RETURNING name"
        )
        assert read_stopped(server, person) == ["김관리"]
    server.start()
    # 이미 쓰던 데이터의 보호를 말없이 낮추지 않는다.
    assert _saved(server) == kept
    only = server.register(None, *(["--recover"] if used else []))
    if used:
        # 기기가 하나뿐인 관리자는 이 PC의 명령으로 낮춘다.
        _refused(server.change(only, **ISSUE), 2)
        assert server.command("change-devices", "1").returncode == 0
    assert server.change(only, **ISSUE)[0] == 200
