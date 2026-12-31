"""등록, 로그인, 다시 확인."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, get_args

import pytest
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from automaticdb.access.job import Reason
from automaticdb.postgres import ACCESS_ROLE, STATE_ROLE
from automaticdb.web.jobs import REASONS
from tests.conftest import KEEPER, WEB, Server, as_account, wait_for
from tests.device import Device

#: 로그인하지 않고 부를 수 있는 것. 새 주소를 여기에 더할 때는 까닭이 있어야 한다.
_OPEN = {
    ("get", "/v1/health"),
    ("post", "/v1/login"),
    ("post", "/v1/login/{login_id}"),
    ("post", "/v1/registrations"),
    ("post", "/v1/registrations/{registration_id}"),
}


def test_every_other_address_needs_a_login(server: Server) -> None:
    _, described, _ = server.send("/v1/openapi.json")
    seen = {(method, path) for path, item in described["paths"].items() for method in item}
    assert seen > _OPEN
    for method, path in seen - _OPEN:
        status, answer, headers = server.send(
            path, None if method == "get" else {}, method=method.upper()
        )
        assert (status, answer["error"]["code"]) == (401, "not_authenticated"), path
        assert headers["WWW-Authenticate"] == "Bearer"


def test_the_cookie_alone_is_not_enough(server: Server) -> None:
    cookie = {"Cookie": server.login["Cookie"]}
    page = {"X-AutomaticDB-Page": server.login["X-AutomaticDB-Page"]}
    wrong = {"X-AutomaticDB-Page": "x"}
    assert server.send("/v1/tables", headers={**cookie, **page})[0] == 200
    for headers in (cookie, page, {**cookie, **wrong}):
        assert server.send("/v1/tables", headers=headers)[0] == 401


def test_login_does_not_tell_who_is_registered(server: Server) -> None:
    asked = server.ask("/v1/login", {})
    assert asked["options"]["rpId"] == "localhost"
    assert asked["options"]["allowCredentials"] == []
    assert asked["options"]["userVerification"] == "required"


@pytest.fixture(scope="module")
def desk(new_server: Callable[[], Server]) -> tuple[Server, Device]:
    """로그인을 바꿔 보는 시험이 함께 쓰는 것과 그 관리자의 기기."""
    server = new_server()
    server.start()
    wait_for(lambda: "setup-code" in server.output.read_text(), "등록하라고 알리기")
    _, answer, _ = server.send("/v1/health")
    assert "no_person" in [item["code"] for item in answer["notes"]]
    return server, server.register()


def _try_login(server: Server, device: Device, **edit: Any) -> tuple[int, dict[str, Any], Any]:
    asked = server.ask("/v1/login", {})
    credential = device.sign(edit.pop("options", asked["options"]))
    credential["response"].update(edit)
    return server.send(f"/v1/login/{asked['login_id']}", {"credential": credential})


def test_login_and_logout(desk: tuple[Server, Device]) -> None:
    server, device = desk
    status, _, headers = _try_login(server, device)
    assert status == 200
    cookie = headers["Set-Cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    server.log_in(device)
    assert server.ask("/v1/session")["name"] == "김관리"
    old = server.login
    server.ask("/v1/logout", {})
    assert server.send("/v1/session", headers=old)[0] == 401
    server.log_in(device)


def _copy(device: Device, **changes: Any) -> Device:
    fields = {name: getattr(device, name) for name in device.__dataclass_fields__}
    return Device(**{**fields, **changes})


def test_a_wrong_answer_does_not_log_in(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    device = server.register()
    other = server.ask("/v1/login", {})["options"]
    stranger = Device(server.origin, handle=device.handle)
    attempts = {
        "등록하지 않은 기기": (stranger, {}),
        "다른 열쇠의 서명": (_copy(device, key=stranger.key), {}),
        "다른 화면에서 한 서명": (_copy(device, origin="http://localhost:1"), {}),
        "다른 이름에 묶인 서명": (_copy(device, rp_id="evil.example"), {}),
        "본인을 확인하지 않은 기기": (_copy(device, verifies=False), {}),
        "다른 물음에 한 서명": (device, {"options": other}),
        "다른 사람의 번호": (device, {"userHandle": "AAAA"}),
        "번호가 없음": (device, {"userHandle": None}),
        "앞서 쓴 횟수": (_copy(device, counter=0), {}),
        "글자가 깨진 서명": (device, {"signature": "!"}),
        "빈 답": (device, {"authenticatorData": "AA"}),
    }
    for name, (tried, edit) in attempts.items():
        status, answer, headers = _try_login(server, tried, **edit)
        # 한 자리에서 열 번 틀리면 막는다. 등록하지 않은 기기는 누구의 것인지 몰라 세지 않는다.
        assert (status, answer["error"]["code"]) == (401, "not_authenticated"), name
        assert "Set-Cookie" not in headers
    status, answer, headers = _try_login(server, device)
    assert (status, answer["error"]["code"]) == (429, "too_many_requests")
    assert 0 < int(headers["Retry-After"]) <= 900
    # 15분이 지나면 다시 들어온다.
    waited = as_account(
        server,
        WEB,
        STATE_ROLE,
        "UPDATE access.login_failure SET last_at = last_at - interval '15 minutes'",
    )
    assert waited.returncode == 0, waited.stderr
    server.log_in(device)


def test_a_login_answer_works_once_and_soon(desk: tuple[Server, Device]) -> None:
    server, device = desk
    asked = server.ask("/v1/login", {})
    body = {"credential": device.sign(asked["options"])}
    assert server.send(f"/v1/login/{asked['login_id']}", body)[0] == 200
    assert server.send(f"/v1/login/{asked['login_id']}", body)[0] == 401
    asked = server.ask("/v1/login", {})
    late = as_account(
        server, WEB, STATE_ROLE, "UPDATE access.login_challenge SET expires_at = now()"
    )
    assert late.returncode == 0, late.stderr
    body = {"credential": device.sign(asked["options"])}
    assert server.send(f"/v1/login/{asked['login_id']}", body)[0] == 401


@pytest.mark.parametrize(
    "age", ["last_used_at = now() - interval '31 minutes'", "created_at = now() - interval '13 h'"]
)
def test_a_login_ends_by_itself(desk: tuple[Server, Device], age: str) -> None:
    server, device = desk
    server.log_in(device)
    assert server.call("/v1/session")[0] == 200
    aged = as_account(server, WEB, STATE_ROLE, f"UPDATE access.session SET {age}")
    assert aged.returncode == 0, aged.stderr
    assert server.call("/v1/session")[0] == 401
    server.log_in(device)


def test_a_screen_left_open_does_not_keep_the_login(desk: tuple[Server, Device]) -> None:
    server, device = desk
    server.log_in(device)
    late = "UPDATE access.session SET last_used_at = now() - interval '10 minutes'"
    assert as_account(server, WEB, STATE_ROLE, late).returncode == 0
    fresh = "SELECT max(last_used_at) > now() - interval '1 minute' FROM access.session"
    for headers, expected in (({"X-AutomaticDB-Watch": "1"}, "False"), ({}, "True")):
        assert server.call("/v1/session", headers=headers)[0] == 200
        assert as_account(server, WEB, STATE_ROLE, fresh).stdout.strip() == expected


def test_setup_codes(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    assert server.command("setup-code", "--recover").returncode == 1

    def begin(code: str, name: str | None = "김관리", **headers: str) -> tuple[int, Any]:
        body = {"code": code, "name": name, "label": "기기"}
        status, answer, _ = server.send("/v1/registrations", body, headers)
        return status, answer

    old = server.setup_code()
    code = server.setup_code()
    # 새로 내면 앞서 낸 것은 쓸 수 없다.
    for wrong in (old, "0000-0000-0000-0000", "", "x" * 101):
        assert begin(wrong)[0] in (400, 401), wrong
    assert begin(code, None)[1]["error"]["code"] == "invalid_request"
    assert begin(code, "두\n줄")[1]["error"]["code"] == "invalid_request"
    assert begin(code, **{"X-Forwarded-For": "10.0.0.1"})[0] == 403

    # 기기의 답이 틀리면 코드는 남는다. 같은 코드로 다시 할 수 있다.
    device = Device(server.origin, verifies=False)
    status, asked = begin(code)
    assert status == 200
    path = f"/v1/registrations/{asked['data']['registration_id']}"
    body = {"credential": device.register(asked["data"]["options"])}
    assert server.send(path, body)[1]["error"]["code"] == "not_confirmed"
    device.verifies = True
    body = {"credential": device.register(asked["data"]["options"])}
    assert server.send(path, body)[1]["error"]["code"] == "conflict"

    # 소문자와 빈칸으로 옮겨 적어도 되고, 두 번 시작해도 등록은 한 번만 된다.
    _, first = begin(code.lower().replace("-", " "))
    _, second = begin(code)
    for asked, expected in ((first, 200), (second, 401)):
        path = f"/v1/registrations/{asked['data']['registration_id']}"
        new = Device(server.origin)
        body = {"credential": new.register(asked["data"]["options"])}
        # 앞의 등록이 코드를 쓰면 그 코드로 시작한 다른 등록도 사라진다.
        assert server.send(path, body)[0] in (expected, 409)
    assert begin(code)[0] == 401
    again = server.command("setup-code")
    assert again.returncode == 1
    assert "이미 등록된 관리자가" in again.stderr


#: 설정 코드의 기한만 지나게 한다. 그 코드로 하던 등록은 그대로 둔다.
_EXPIRE_CODE = """
DO $$
DECLARE old access.registration;
BEGIN
    SELECT * INTO old FROM access.registration ORDER BY expires_at DESC LIMIT 1;
    WITH gone AS (DELETE FROM access.invitation RETURNING *)
    INSERT INTO access.invitation (code_hash, recovers, allows_synced, expires_at)
    SELECT code_hash, recovers, allows_synced, now() FROM gone;
    IF old.registration_id IS NOT NULL THEN
        INSERT INTO access.registration SELECT old.*;
    END IF;
END
$$
"""


def _as_keeper(server: Server, *statements: str) -> str:
    done = as_account(server, KEEPER, ACCESS_ROLE, *statements)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_setup_codes_and_registrations_end(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()

    def begin(code: str) -> tuple[int, Any]:
        body = {"code": code, "name": "김관리", "label": "기기"}
        status, answer, _ = server.send("/v1/registrations", body)
        return status, answer

    def finish(asked: dict[str, Any]) -> tuple[int, str]:
        body = {"credential": Device(server.origin).register(asked["data"]["options"])}
        path = f"/v1/registrations/{asked['data']['registration_id']}"
        status, answer, _ = server.send(path, body)
        return status, answer["error"]["code"]

    # 시작하고 5분이 지나면 마칠 수 없다. 코드는 남아 다시 시작할 수 있다.
    code = server.setup_code()
    _, asked = begin(code)
    _as_keeper(
        server,
        "WITH old AS (DELETE FROM access.registration RETURNING *)"
        " INSERT INTO access.registration SELECT registration_id, code_hash, account_id, handle,"
        " name, label, challenge, now() FROM old",
    )
    assert finish(asked) == (409, "conflict")
    # 코드의 기한이 지나면 시작할 수도, 이미 시작한 것을 마칠 수도 없다.
    status, asked = begin(code)
    assert status == 200
    _as_keeper(server, _EXPIRE_CODE)
    assert _as_keeper(server, "SELECT count(*) FROM access.registration") == "1"
    assert finish(asked) == (401, "not_authenticated")
    assert begin(code)[0] == 401
    server.register()


@pytest.mark.parametrize("name", ["", "  ", "두\n줄", "내\u00a0맥북", "내\u3000맥북", "👩\u200d💻"])
def test_an_unusable_name_is_refused_before_asking_the_device(
    desk: tuple[Server, Device], name: str
) -> None:
    server, device = desk
    body = {"code": "아무 코드", "name": "김관리", "label": name}
    status, answer, _ = server.send("/v1/registrations", body)
    assert (status, answer["error"]["message"]) == (400, "사용할 수 없는 이름입니다.")
    assert answer["error"]["where"] == "label"
    status, answer = server.change(device, action="device.add", label=name)
    assert (status, answer["error"]["message"]) == (400, "사용할 수 없는 이름입니다.")


def test_letters_the_db_cannot_hold(desk: tuple[Server, Device]) -> None:
    server, device = desk
    asked = server.ask("/v1/login", {})
    signed = device.sign(asked["options"])
    signed["response"]["signature"] = "x\x00"
    assert server.send(f"/v1/login/{asked['login_id']}", {"credential": signed})[0] == 400
    made = Device(server.origin).register({"user": {"id": "AAAA"}, "challenge": "AAAA"})
    path = "/v1/registrations/00000000-0000-0000-0000-000000000000"
    for broken in (
        {**made, "id": "x\x00"},
        {**made, "response": {**made["response"], "transports": ["\x00"]}},
        {**made, "response": {**made["response"], "attestationObject": "\x00"}},
    ):
        status, answer, _ = server.send(path, {"credential": broken})
        assert (status, answer["error"]["code"]) == (400, "invalid_request")


def test_recovery_cuts_everything_old(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    lost = server.register()
    assert server.add_device(lost, Device(server.origin))[0] == 200
    status, issued = server.change(
        lost, action="token.issue", label="x", abilities=["data:read"], all_tables=True
    )
    assert status == 200, issued
    token = {"Authorization": f"Bearer {issued['data']['token']}"}
    assert server.send("/v1/tables", headers=token)[0] == 200
    old_login = server.login
    # 잃은 기기로 하던 등록과 변경도 남지 않는다.
    _ask_to_add(server, lost)
    _propose(server)
    waiting = (
        "SELECT (SELECT count(*) FROM access.registration)"
        " || ' ' || (SELECT count(*) FROM access.confirmation)"
    )
    assert _as_keeper(server, waiting) == "1 1"

    server.register(None, "--recover")
    assert _as_keeper(server, waiting) == "0 0"
    # 이름은 예전 것을 그대로 쓴다.
    assert server.ask("/v1/session")["name"] == "김관리"
    assert len(server.ask("/v1/admin/devices")["devices"]) == 1
    assert server.send("/v1/session", headers=old_login)[0] == 401
    assert server.send("/v1/tables", headers=token)[0] == 401
    assert _try_login(server, lost)[0] == 401
    assert "기존 패스키" in server.output.read_text()


def test_a_device_is_registered_once(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first, second = server.register(), Device(server.origin)
    assert server.add_device(first, second)[0] == 200
    assert server.add_device(first, second)[1]["error"]["code"] == "conflict"


@pytest.fixture(scope="module")
def pair(new_server: Callable[[], Server]) -> tuple[Server, Device, Device]:
    """기기 둘을 등록해 둔 것."""
    server = new_server()
    server.start()
    first, second = server.register(), Device(server.origin)
    assert server.add_device(first, second)[0] == 200
    return server, first, second


def _propose(server: Server, days: int = 7) -> tuple[str, dict[str, Any]]:
    change = {
        "action": "token.issue",
        "label": f"{days}일",
        "abilities": ["data:read"],
        "all_tables": True,
        "days": days,
    }
    asked = server.ask("/v1/admin/confirmations", {"change": change})
    return f"/v1/admin/confirmations/{asked['confirmation_id']}", asked["options"]


def test_a_confirmation_is_bound_to_one_change(pair: tuple[Server, Device, Device]) -> None:
    server, device, _ = pair

    def tokens() -> int:
        return len(server.ask("/v1/admin/tokens")["tokens"])

    before = tokens()
    small, small_options = _propose(server, 1)
    large, _ = _propose(server, 365)
    # 하루짜리에 한 확인으로 1년짜리를 발급할 수 없다.
    signed = {"credential": device.sign(small_options)}
    status, answer = server.call(large, signed)
    assert (status, answer["error"]["code"]) == (403, "not_confirmed")
    assert tokens() == before
    # 틀린 확인을 쓴 변경은 버린다. 맞는 확인도 한 번만 쓴다.
    assert server.call(large, signed)[1]["error"]["code"] == "conflict"
    assert server.call(small, {"credential": device.sign(small_options)})[0] == 200
    assert server.call(small, {"credential": device.sign(small_options)})[0] == 409
    assert tokens() == before + 1


def test_every_refusal_is_explained() -> None:
    assert set(REASONS) == set(get_args(Reason))


def test_a_change_is_checked_again_when_confirmed(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first, second = server.register(), Device(server.origin)
    assert server.add_device(first, second)[0] == 200
    assert server.change(first, action="change_devices.set", devices=2)[0] == 200
    path, options = _propose(server)
    ids = [d["device_id"] for d in server.ask("/v1/admin/devices")["devices"]]
    assert server.change(first, action="device.remove", device_id=ids[1])[0] == 200
    # 적어 둘 때는 기기가 둘이었지만 지금은 하나다.
    status, answer = server.call(path, {"credential": first.sign(options)})
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert server.ask("/v1/admin/tokens")["tokens"] == []


def test_a_login_signature_is_not_a_confirmation(pair: tuple[Server, Device, Device]) -> None:
    server, device, _ = pair
    path, _ = _propose(server)
    login = server.ask("/v1/login", {})
    assert server.call(path, {"credential": device.sign(login["options"])})[0] == 403


@pytest.mark.parametrize("how", ["stranger", "unverified", "copied", "late"])
def test_a_confirmation_needs_a_registered_device_now(
    pair: tuple[Server, Device, Device], how: str
) -> None:
    server, device, _ = pair
    path, options = _propose(server)
    if how == "stranger":
        credential = Device(server.origin).sign(options)
    elif how == "unverified":
        credential = _copy(device, verifies=False, counter=device.counter + 100).sign(options)
    elif how == "copied":
        # 앞서 쓴 횟수로 답하면 베낀 기기로 본다.
        credential = _copy(device, counter=0).sign(options)
    else:
        credential = device.sign(options)
        late = as_account(
            server,
            KEEPER,
            ACCESS_ROLE,
            "WITH old AS (DELETE FROM access.confirmation RETURNING *)"
            " INSERT INTO access.confirmation SELECT confirmation_id, account_id, change,"
            " challenge, now() FROM old",
        )
        assert late.returncode == 0, late.stderr
    status, _ = server.call(path, {"credential": credential})
    assert status == (409 if how == "late" else 403)


def test_a_device_cannot_be_added_without_the_confirmation(
    pair: tuple[Server, Device, Device],
) -> None:
    server, device, _ = pair
    options = _propose(server)[1]
    fake = {**options, "user": {"id": "AAAA"}}
    body = {
        "registration_id": "00000000-0000-0000-0000-000000000000",
        "credential": Device(server.origin).register(fake),
    }
    assert server.call("/v1/admin/devices", body)[1]["error"]["code"] == "conflict"
    # 기기를 더하는 등록을 설정 코드의 주소로 마칠 수 없다. 거기서는 로그인까지 된다.
    status, asked = server.change(device, action="device.add", label="x")
    assert status == 200
    path = f"/v1/registrations/{asked['data']['registration_id']}"
    new = Device(server.origin)
    body = {"credential": new.register(asked["data"]["options"])}
    assert server.send(path, body)[0] == 409


def _ask_to_add(server: Server, device: Device) -> dict[str, Any]:
    """기기를 더하겠다고 하고, 브라우저에 넘길 물음을 받는다."""
    status, asked = server.change(device, action="device.add", label="x")
    assert status == 200, asked
    options: dict[str, Any] = asked["data"]["options"]
    return options


def _excluded(options: dict[str, Any]) -> set[bytes]:
    return {base64url_to_bytes(known["id"]) for known in options["excludeCredentials"]}


def test_removing_a_device_ends_its_login(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first, second = server.register(), Device(server.origin)
    server.add_device(first, second)
    first_login = server.login
    server.log_in(second)
    ids = [d["device_id"] for d in server.ask("/v1/admin/devices")["devices"]]
    assert server.change(second, action="device.remove", device_id=999)[0] == 409
    assert server.change(second, action="device.remove", device_id=ids[0])[0] == 200
    assert server.send("/v1/session", headers=first_login)[0] == 401
    assert _try_login(server, first)[0] == 401
    assert server.ask("/v1/session")["device_id"] == ids[1]


def _recover(server: Server, device: Device, *words: str) -> tuple[int, dict[str, Any]]:
    """되살려 본다. 되면 그 기기로 로그인해 둔다."""
    code = server.setup_code("--recover", *words)
    asked = server.ask("/v1/registrations", {"code": code, "name": None, "label": "새 기기"})
    body = {"credential": device.register(asked["options"])}
    status, answer, _ = server.send(f"/v1/registrations/{asked['registration_id']}", body)
    return status, answer


def test_synced_passkeys_can_be_refused(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    synced, also_synced = (Device(server.origin, synced=True) for _ in range(2))
    server.register(synced)
    assert server.add_device(synced, also_synced)[0] == 200
    refuse = {"action": "login_policy.set", "synced_devices": "restricted"}
    allow = {"action": "login_policy.set", "synced_devices": "allowed"}
    # 막은 뒤에도 변경에 필요한 수가 남아야 설정을 다시 바꿀 수 있다. 모자라면 막을 수 없다.
    assert server.change(synced, action="change_devices.set", devices=2)[0] == 200
    key, other_key = Device(server.origin), Device(server.origin)
    for new in (key, other_key):
        status, answer = server.change(synced, **refuse)
        assert (status, answer["error"]["code"]) == (409, "conflict")
        assert "2개 이상" in answer["error"]["message"]
        assert server.add_device(synced, new)[0] == 200
    assert server.change(synced, **refuse)[0] == 200
    assert server.ask("/v1/admin/settings")["login_policy"]["synced_devices"] == "restricted"
    status, answer = server.add_device(key, Device(server.origin, synced=True))
    assert status == 409
    assert "동기화" in answer["error"]["message"]
    devices = server.ask("/v1/admin/devices")["devices"]
    assert [d["usable_until"] is not None for d in devices] == [True, True, False, False]

    # 14일 동안은 예전 것으로도 들어오고, 그 뒤에는 못 들어온다. 언제 등록했든 막은 때부터 센다.
    server.log_in(also_synced)
    old_login = server.login
    assert server.send("/v1/session", headers=old_login)[0] == 200
    _as_keeper(
        server, "UPDATE access.login_policy SET changed_at = changed_at - interval '15 days'"
    )
    # 켜 둔 로그인도 함께 끊긴다.
    assert server.send("/v1/session", headers=old_login)[0] == 401
    assert _try_login(server, also_synced)[0] == 401
    assert _try_login(server, synced)[0] == 401
    server.log_in(key)
    usable = [d["usable"] for d in server.ask("/v1/admin/devices")["devices"]]
    assert usable == [False, False, True, True]

    # 다시 허용하면 쓸 수 있게 되므로, 못 쓰는 동안에도 또 등록하지 못하게 알린다.
    every = {d.credential_id for d in (synced, also_synced, key, other_key)}
    assert _excluded(_ask_to_add(server, key)) == every
    # 막은 지 14일이 지나도 스스로 되돌릴 수 있다.
    assert server.change(key, **allow)[0] == 200
    assert _try_login(server, also_synced)[0] == 200


def test_the_last_lasting_device_stays(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    key, other_key = server.register(), Device(server.origin)
    synced = Device(server.origin, synced=True)
    for new in (other_key, synced):
        assert server.add_device(key, new)[0] == 200
    refuse = {"action": "login_policy.set", "synced_devices": "restricted"}
    assert server.change(key, **refuse)[0] == 200
    ids = [d["device_id"] for d in server.ask("/v1/admin/devices")["devices"]]
    assert server.change(key, action="device.remove", device_id=ids[1])[0] == 200
    # 남은 하나가 곧 못 쓰게 될 기기라면 지울 수 없다.
    status, answer = server.change(key, action="device.remove", device_id=ids[0])
    assert (status, answer["error"]["code"]) == (409, "conflict")


def test_recovery_while_synced_passkeys_are_refused(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    key = server.register()
    assert server.add_device(key, Device(server.origin))[0] == 200
    refuse = {"action": "login_policy.set", "synced_devices": "restricted"}
    assert server.change(key, **refuse)[0] == 200
    alone = server.command("setup-code", "--allow-synced")
    assert alone.returncode == 1
    assert "--recover" in alone.stderr

    # 따로 허락하지 않으면 거절하고, 예전 기기와 설정은 그대로다. 할 수 있는 일을 알려 준다.
    phone = Device(server.origin, synced=True)
    told = server.command("setup-code", "--recover").stdout
    assert "--allow-synced" in told
    status, answer = _recover(server, phone)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert "--allow-synced" in answer["error"]["what_to_do"]
    server.log_in(key)

    # 허락한 코드라도 동기화되지 않는 기기로 되살리면 설정은 그대로다.
    new_key = Device(server.origin)
    assert _recover(server, new_key, "--allow-synced")[0] == 200
    server.log_in(new_key)
    assert server.ask("/v1/admin/settings")["login_policy"]["synced_devices"] == "restricted"
    # 동기화되는 패스키로 되살리면 설정도 풀려, 그 기기를 14일 뒤에도 쓸 수 있다.
    assert _recover(server, phone, "--allow-synced")[0] == 200
    server.log_in(phone)
    assert server.ask("/v1/admin/settings")["login_policy"]["synced_devices"] == "allowed"
    [device] = server.ask("/v1/admin/devices")["devices"]
    assert (device["usable"], device["usable_until"]) == (True, None)
    assert _try_login(server, new_key)[0] == 401


def test_the_browser_learns_what_is_registered(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    first, second = server.register(), Device(server.origin)
    assert _excluded(_ask_to_add(server, first)) == {first.credential_id}
    assert server.add_device(first, second)[0] == 200
    asked = _ask_to_add(server, second)
    assert _excluded(asked) == {first.credential_id, second.credential_id}
    # 사람을 가리키는 번호는 늘 같다. 그래야 기기가 같은 사람의 것인지 안다.
    assert asked["user"]["id"] == bytes_to_base64url(first.handle)

    # 되살릴 때는 예전 기기가 모두 지워지므로, 손에 있는 기기를 다시 등록할 수 있어야 한다.
    code = server.setup_code("--recover")
    body = {"code": code, "name": "김관리", "label": "x"}
    asked = server.ask("/v1/registrations", body)["options"]
    assert _excluded(asked) == set()
    assert asked["user"]["id"] == bytes_to_base64url(first.handle)
