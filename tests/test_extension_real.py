"""PyPI에 올라온 진짜 확장을 찾고, 설치하고, 쓰고, 지운다.

인터넷에 접속하므로 `AUTOMATICDB_TEST_PYPI=1`을 적었을 때만 한다.
"""

from __future__ import annotations

import http.cookiejar
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import Server, wait_for

pytestmark = pytest.mark.skipif(
    os.environ.get("AUTOMATICDB_TEST_PYPI") != "1",
    reason="PyPI에서 받는 시험은 AUTOMATICDB_TEST_PYPI=1을 적었을 때만 한다",
)

_PATH = "/v1/admin/extensions"


def _told(server: Server) -> dict[str, Any]:
    [one] = server.ask(_PATH)["extensions"]
    assert one["why"] is None
    found: dict[str, Any] = one
    return found


def _settled(server: Server, limit_s: float = 300) -> dict[str, Any]:
    wait_for(lambda: _told(server)["step"] is None, "하던 일", limit_s)
    return _told(server)


def _visit(url: str) -> str:
    """브라우저처럼 토큰을 쿠키로 바꾸고 첫 화면을 연다."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    with opener.open(url, timeout=20):
        pass
    with opener.open(urllib.parse.urljoin(url, "/"), timeout=20) as answer:
        page: str = answer.read().decode()
        return page


def test_the_newest_version_is_installed_and_used(new_server: Callable[[], Server]) -> None:
    server = new_server()
    server.start()
    device = server.register()
    assert _told(server)["state"] == "none"

    server.ask(f"{_PATH}/etl/look", {})
    offer = _settled(server)["offer"]
    assert offer, _told(server)
    began = time.monotonic()
    status, answer = server.change(
        device,
        action="extension.install",
        extension="etl",
        version=offer["version"],
        sha256=offer["sha256"],
    )
    assert status == 200, answer
    done = _settled(server)
    assert (done["version"], done["failure"]) == (offer["version"], None), server.output.read_text()
    print(f"설치 {offer['version']}: {time.monotonic() - began:.1f}초")
    wait_for(lambda: _told(server)["state"] == "running", "켜기")
    url = server.ask(f"{_PATH}/etl/open", {})["url"]
    assert '<div id="root">' in _visit(url)
    # 토큰 없이 주소만으로는 열리지 않는다.
    with pytest.raises(urllib.error.HTTPError):
        _visit(url.split("?")[0])

    # 다시 켜도 인터넷 없이 그대로 쓴다.
    server.stop()
    server.start()
    server.log_in(device)
    wait_for(lambda: _told(server)["state"] == "running", "다시 켜기")
    server.ask(f"{_PATH}/etl/look", {})
    again = _settled(server)
    assert (again["offer"], again["failure"]) == (None, None)
    assert again["checked_at"]

    assert server.change(device, action="extension.remove", extension="etl", forget=True)[0] == 200
    gone = _settled(server)
    assert (gone["version"], gone["state"]) == (None, "none")
    left = [path for path in (server.home / "extensions" / "etl").rglob("*") if path.is_file()]
    assert {path.name for path in left} <= {"done.json"}
