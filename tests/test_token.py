"""프로그램이 쓰는 토큰."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from automaticdb.postgres import ACCESS_ROLE, STATE_ROLE
from tests.conftest import KEEPER, WEB, Server, as_account, read_stopped
from tests.device import Device

ORDERS = "sample_purchase_order"


class Desk:
    """기기 둘과 지어낸 자료가 있는 것. 토큰을 발급해 본다."""

    def __init__(self, server: Server) -> None:
        self.server = server
        server.start()
        assert server.command("sample").returncode == 0
        self.device = server.register()
        assert server.add_device(self.device, Device(server.origin))[0] == 200

    def issue(self, **change: Any) -> tuple[int, dict[str, Any]]:
        body = {"action": "token.issue", "label": "시험", "abilities": ["data:read"], **change}
        return self.server.change(self.device, **body)

    def token(self, **change: Any) -> tuple[int, dict[str, str]]:
        status, answer = self.issue(**change)
        assert status == 200, answer
        text = answer["data"]["token"]
        return answer["data"]["token_id"], {"Authorization": f"Bearer {text}"}

    def send(
        self, headers: dict[str, str], path: str, body: Any = None
    ) -> tuple[int, dict[str, Any]]:
        status, answer, _ = self.server.send(path, body, headers)
        return status, answer


@pytest.fixture(scope="module")
def desk(new_server: Callable[[], Server]) -> Desk:
    return Desk(new_server())


def test_calls_outside_the_scope_are_refused(desk: Desk) -> None:
    _, token = desk.token(tables=[ORDERS])
    for path, body in (
        ("/v1/tables/sample_supplier", None),
        ("/v1/query", {"table": "sample_supplier"}),
        # 없는 표인지, 범위 밖의 표인지 가려 주지 않는다.
        ("/v1/tables/nope", None),
        ("/v1/admin/tokens", None),
        ("/v1/admin/tokens/stop-all", {}),
        ("/v1/admin/confirmations", {"change": {"action": "device.add", "label": "x"}}),
        ("/v1/session", None),
        ("/v1/logout", {}),
    ):
        status, answer = desk.send(token, path, body)
        assert (status, answer["error"]["code"]) == (403, "out_of_scope"), path


def test_a_token_sees_nothing_until_columns_are_designated(desk: Desk) -> None:
    for change in ({"tables": [ORDERS]}, {"all_tables": True}):
        _, token = desk.token(**change)
        status, answer = desk.send(token, "/v1/tables")
        assert (status, answer["data"]["tables"]) == (200, [])
        assert [item["code"] for item in answer["notes"]] == ["nothing_designated"]
        for path, body in ((f"/v1/tables/{ORDERS}", None), ("/v1/query", {"table": ORDERS})):
            status, answer = desk.send(token, path, body)
            assert (status, answer["error"]["code"]) == (404, "table_not_available")
            assert "data" not in answer


def test_a_login_does_not_widen_a_token(desk: Desk) -> None:
    _, token = desk.token(tables=[ORDERS])
    both = {**desk.server.login, **token}
    assert desk.send(both, "/v1/query", {"table": ORDERS})[0] == 404
    for bad in ("Bearer adb_x", "Bearer", "Basic eDp4", ""):
        both = {**desk.server.login, "Authorization": bad}
        assert desk.send(both, "/v1/tables")[0] == 401, bad


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"tables": [ORDERS], "all_tables": True},
        {"tables": [ORDERS, ORDERS]},
        {"tables": ["nope"]},
        {"all_tables": True, "abilities": []},
        {"all_tables": True, "abilities": ["settings:manage"]},
        {"all_tables": True, "days": 1000},
        {"all_tables": True, "max_rows": 1001},
        {"all_tables": True, "label": ""},
        {"all_tables": True, "label": "x\n[automaticdb] 꾸며 낸 줄"},
        {"all_tables": True, "destination": "internal"},
    ],
)
def test_a_token_needs_a_clear_scope(desk: Desk, change: dict[str, Any]) -> None:
    status, answer = desk.issue(**change)
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


def test_stopping_a_token_works_at_once(desk: Desk) -> None:
    first, one = desk.token(all_tables=True)
    _, two = desk.token(all_tables=True)
    assert desk.server.ask(f"/v1/admin/tokens/{first}/stop", {}) == {"stopped": 1}
    assert desk.server.ask(f"/v1/admin/tokens/{first}/stop", {}) == {"stopped": 0}
    assert desk.send(one, "/v1/tables")[0] == 401
    assert desk.send(two, "/v1/tables")[0] == 200
    assert desk.server.ask("/v1/admin/tokens/stop-all", {})["stopped"] >= 1
    assert desk.send(two, "/v1/tables")[0] == 401
    listed = {t["token_id"]: t["status"] for t in desk.server.ask("/v1/admin/tokens")["tokens"]}
    assert listed[first] == "stopped"


def test_an_unused_token_stops_by_itself(desk: Desk) -> None:
    token_id, token = desk.token(all_tables=True)
    assert desk.send(token, "/v1/tables")[0] == 200
    aged = as_account(
        desk.server,
        WEB,
        STATE_ROLE,
        "UPDATE access.token_use SET last_used_at = now() - interval '61 days'"
        f" WHERE token_id = {token_id}",
    )
    assert aged.returncode == 0, aged.stderr
    assert desk.send(token, "/v1/tables")[0] == 401
    listed = {t["token_id"]: t["status"] for t in desk.server.ask("/v1/admin/tokens")["tokens"]}
    assert listed[token_id] == "idle"


def test_a_token_ends_on_its_day(desk: Desk) -> None:
    token_id, token = desk.token(all_tables=True)
    # 같은 토큰을 기한만 지난 것으로 바꿔 넣을 수 없어, 값을 아는 토큰을 기한만 다르게 둘 넣는다.
    copy = (
        "INSERT INTO access.api_token (token_hash, account_id, label, abilities, all_tables,"
        " max_rows, calls_per_minute, calls_per_day, expires_at)"
        " SELECT sha256('{0}'), account_id, '{0}', abilities, all_tables, max_rows,"
        " calls_per_minute, calls_per_day, now() + interval '{1}'"
        f" FROM access.api_token WHERE token_id = {token_id}"
    )
    made = as_account(
        desk.server,
        KEEPER,
        ACCESS_ROLE,
        copy.format("before", "1 day"),
        copy.format("after", "-1 second"),
    )
    assert made.returncode == 0, made.stderr
    assert desk.send(token, "/v1/tables")[0] == 200
    assert desk.send({"Authorization": "Bearer before"}, "/v1/tables")[0] == 200
    assert desk.send({"Authorization": "Bearer after"}, "/v1/tables")[0] == 401
    listed = {t["label"]: t["status"] for t in desk.server.ask("/v1/admin/tokens")["tokens"]}
    assert (listed["before"], listed["after"]) == ("active", "expired")


def test_a_name_that_cannot_be_a_table(desk: Desk) -> None:
    status, answer = desk.issue(tables=["x\x00"])
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    _, token = desk.token(tables=[ORDERS])
    for path, body in (("/v1/tables/%00", None), ("/v1/query", {"table": "x\x00"})):
        status, answer = desk.send(token, path, body)
        assert (status, answer["error"]["code"]) == (403, "out_of_scope")


def test_calls_are_counted(desk: Desk) -> None:
    _, token = desk.token(all_tables=True, calls_per_minute=2)
    # 분이 바뀌는 때에 걸려도 다섯 번 가운데 세 번은 같은 1분에 든다.
    answers = [desk.server.send("/v1/tables", headers=token) for _ in range(5)]
    refused = [(a, h) for status, a, h in answers if status == 429]
    assert refused
    assert refused[0][0]["error"]["code"] == "too_many_requests"
    assert 0 < int(refused[0][1]["Retry-After"]) <= 60
    _, token = desk.token(all_tables=True, calls_per_day=1)
    answers = [desk.server.send("/v1/tables", headers=token) for _ in range(3)]
    assert answers[-1][0] == 429


def test_secrets_are_kept_only_as_hashes(desk: Desk) -> None:
    _, token = desk.token(all_tables=True)
    desk.send(token, "/v1/tables")
    secrets = [
        token["Authorization"].split()[1],
        desk.server.login["Cookie"].split("=", 1)[1],
        desk.server.login["X-AutomaticDB-Page"],
    ]
    # 볼 수 있는 표를 모두 글자로 읽어서 찾는다.
    tables = ("job", "session", "device", "account", "registration", "confirmation")
    texts = [desk.server.output.read_text()]
    for table in (*tables, "invitation"):
        answer = as_account(
            desk.server,
            KEEPER,
            ACCESS_ROLE,
            f"SELECT coalesce(string_agg(t::text, ' '), '') FROM access.{table} t",
        )
        assert answer.returncode == 0, answer.stderr
        texts.append(answer.stdout)
    texts.append(
        as_account(
            desk.server, WEB, STATE_ROLE, "SELECT string_agg(t::text, ' ') FROM access.api_token t"
        ).stdout
    )
    assert "시험" in texts[-1]
    for secret in secrets:
        assert len(secret) > 20
        assert not any(secret in text for text in texts)


def test_every_grant_is_written_down(new_server: Callable[[], Server]) -> None:
    desk = Desk(new_server())
    token_id, _ = desk.token(all_tables=True)
    desk.server.ask(f"/v1/admin/tokens/{token_id}/stop", {})
    told = desk.server.output.read_text()
    for line in ("첫 관리자를 등록했습니다", "패스키를 등록했습니다", "토큰을 발급했습니다: 시험"):
        assert line in told
    # 기록은 웹도 집행도 읽지 못한다. 끄고 나서 DB의 단독 모드로 본다.
    desk.server.stop()
    written = read_stopped(desk.server, "SELECT what FROM access.grant_history ORDER BY history_id")
    assert written == ["account.create", "device.add", "device.add", "token.issue", "token.stop"]
