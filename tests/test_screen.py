"""진짜 브라우저로 화면을 써 본다.

`AUTOMATICDB_TEST_BROWSER`에 크롬 계열 브라우저의 실행 파일이나, 설치해 둔 크롬을 뜻하는
`chrome`을 적었을 때만 한다. 기기는 브라우저가 흉내 내는 것을 쓴다. `AUTOMATICDB_TEST_PICTURES`에
폴더를 적으면 화면을 그림으로 남긴다.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import CDPSession, Page, expect, sync_playwright

from tests.conftest import Server

BROWSER = os.environ.get("AUTOMATICDB_TEST_BROWSER")
PICTURES = os.environ.get("AUTOMATICDB_TEST_PICTURES")

pytestmark = pytest.mark.skipif(BROWSER is None, reason="AUTOMATICDB_TEST_BROWSER를 적지 않았다")


@dataclass
class Screen:
    server: Server
    page: Page
    devices: CDPSession
    #: 화면이 부른 주소와, 브라우저가 알린 잘못.
    requests: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def plug(self, transport: str) -> str:
        """기기를 하나 꽂는다."""
        made: str = self.devices.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": transport,
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                }
            },
        )["authenticatorId"]
        return made

    def touch(self, device: str, *, yes: bool) -> None:
        """이 기기가 물음에 답하게 하거나, 답하지 않게 한다."""
        self.devices.send(
            "WebAuthn.setAutomaticPresenceSimulation", {"authenticatorId": device, "enabled": yes}
        )

    def button(self, name: str) -> None:
        self.page.get_by_role("button", name=name, exact=True).click()

    def title(self, name: str) -> None:
        expect(self.page.get_by_role("heading", level=1)).to_have_text(name)

    def picture(self, name: str) -> None:
        if PICTURES:
            self.page.screenshot(path=Path(PICTURES) / f"{name}.png", full_page=True)


@pytest.fixture
def screen(new_server: Callable[[], Server]) -> Iterator[Screen]:
    server = new_server()
    server.start()
    assert server.command("sample").returncode == 0
    with sync_playwright() as playwright:
        chosen = {"channel": "chrome"} if BROWSER == "chrome" else {"executable_path": BROWSER}
        browser = playwright.chromium.launch(**chosen)
        page = browser.new_page(locale="ko-KR", viewport={"width": 1100, "height": 800})
        page.set_default_timeout(15_000)
        devices = page.context.new_cdp_session(page)
        devices.send("WebAuthn.enable")
        one = Screen(server, page, devices)
        page.on("request", lambda request: one.requests.append(request.url))
        page.on("pageerror", lambda error: one.problems.append(str(error)))
        page.on(
            "console",
            lambda line: one.problems.append(line.text) if line.type == "error" else None,
        )
        yield one
        browser.close()


def test_the_whole_way_through_the_screen(screen: Screen) -> None:
    page, server = screen.page, screen.server
    laptop = screen.plug("internal")

    # 숫자 주소로 열어도 기기가 묶인 이름으로 옮겨 준다.
    page.goto(f"http://127.0.0.1:{server.port}/")
    expect(page).to_have_url(f"{server.origin}/")
    screen.title("첫 관리자 등록")
    page.get_by_label("설정 코드").fill(server.setup_code())
    page.get_by_label("이름", exact=True).fill("김관리")
    # 받은 글자를 HTML로 읽지 않아야 한다.
    page.get_by_label("기기의 이름").fill("<img src=x onerror=alert(1)>")
    screen.picture("1-등록")
    screen.button("기기 등록")

    screen.title("내 기기")
    expect(page.get_by_text("<img src=x onerror=alert(1)> (지금 쓰는 기기)")).to_be_visible()
    expect(page.get_by_text("쓸 수 있는 기기가 하나뿐입니다")).to_be_visible()
    screen.picture("2-기기 하나")

    # 지금 기기로 확인하고 나서 새 기기를 등록한다.
    page.get_by_label("새 기기의 이름").fill("보안 키")
    screen.button("더하기")
    screen.title("새 기기 등록")
    key = screen.plug("usb")
    screen.touch(laptop, yes=False)
    screen.button("새 기기로 확인")
    screen.title("내 기기")
    expect(page.get_by_role("row", name="보안 키")).to_be_visible()
    expect(page.get_by_text("쓸 수 있는 기기가 하나뿐입니다")).to_be_hidden()

    # 같은 기기를 또 등록하면 브라우저가 막고, 먼저 등록한 것은 그대로다.
    page.get_by_label("새 기기의 이름").fill("보안 키 또")
    screen.button("더하기")
    screen.title("새 기기 등록")
    screen.button("새 기기로 확인")
    expect(page.get_by_role("status")).to_contain_text("이미 등록한 기기입니다")
    screen.button("기기")
    expect(page.get_by_role("row", name="보안 키 또")).to_have_count(0)
    kept = screen.devices.send("WebAuthn.getCredentials", {"authenticatorId": key})
    assert len(kept["credentials"]) == 1

    screen.button("표")
    screen.title("표")
    page.get_by_role("row", name="발주내역").get_by_role("button", name="열기").click()
    screen.title("발주내역(예시)")
    expect(page.get_by_role("row")).to_have_count(41)
    expect(page.get_by_role("row", name="PO-0013")).to_contain_text("빈 값")
    screen.picture("3-표")

    screen.button("토큰")
    screen.title("토큰")
    page.get_by_label("이름", exact=True).fill("보고서")
    screen.button("발급")
    expect(page.get_by_role("status")).to_contain_text("표를 하나 이상 고르거나")
    page.get_by_label("거래처(예시) (sample_supplier)").check()
    screen.button("발급")
    token = page.locator("#token")
    expect(token).to_contain_text("adb_")
    text = token.inner_text()
    screen.picture("4-토큰")
    headers = {"Authorization": f"Bearer {text}"}
    assert server.send("/v1/tables", headers=headers)[0] == 200
    # 다시 열면 토큰이 보이지 않는다. 로그인은 그대로다.
    page.reload()
    screen.title("표")
    screen.button("토큰")
    expect(page.get_by_role("row", name="보고서")).to_contain_text("sample_supplier")
    expect(page.get_by_text(text)).to_have_count(0)
    screen.button("멈추기")
    expect(page.get_by_role("row", name="보고서")).to_contain_text("멈춤")
    assert server.send("/v1/tables", headers=headers)[0] == 401

    # 기기가 답하지 않으면 바꾸지 않고, 로그인은 그대로 둔다.
    screen.button("설정")
    screen.devices.send(
        "WebAuthn.setUserVerified", {"authenticatorId": key, "isUserVerified": False}
    )
    screen.button("막기")
    expect(page.get_by_role("status")).to_contain_text("기기 확인을 마치지 못했습니다")
    screen.devices.send(
        "WebAuthn.setUserVerified", {"authenticatorId": key, "isUserVerified": True}
    )
    screen.button("막기")
    expect(page.get_by_text("새로 받지 않습니다")).to_be_visible()
    screen.picture("5-설정")

    # 나갔다가 다른 기기로 들어온다.
    screen.button("로그아웃")
    screen.title("로그인")
    screen.picture("6-로그인")
    screen.button("기기로 로그인")
    screen.title("표")
    screen.button("기기")
    expect(page.get_by_text("보안 키 (지금 쓰는 기기)")).to_be_visible()

    # 쓰던 기기를 지우면 바로 나간다.
    page.get_by_role("row", name="보안 키").get_by_role("button", name="지우기").click()
    screen.title("로그인")
    expect(page.get_by_role("status")).to_contain_text("기기를 지웠습니다")

    # 등록하지 않은 기기로는 들어오지 못하고, 까닭을 알려 준다.
    screen.button("기기로 로그인")
    expect(page.get_by_role("status")).to_contain_text("로그인하지 못했습니다")
    screen.touch(key, yes=False)
    screen.touch(laptop, yes=True)

    # 손에 있는 기기로 되살린다. 거기 남은 예전 패스키가 막지 않아야 한다.
    screen.button("설정 코드가 있습니다")
    screen.title("설정 코드로 되살리기")
    page.get_by_label("설정 코드").fill(server.setup_code("--recover"))
    page.get_by_label("기기의 이름").fill("노트북")
    screen.button("기기 등록")
    screen.title("내 기기")
    expect(page.get_by_role("row", name="노트북 (지금 쓰는 기기)")).to_be_visible()
    screen.button("로그아웃")
    screen.title("로그인")
    screen.button("기기로 로그인")
    screen.title("내 기기")

    assert {url.split("/")[2] for url in screen.requests} == {
        f"127.0.0.1:{server.port}",
        f"localhost:{server.port}",
    }
    # 마지막의 거절(401) 하나 말고는 알린 잘못이 없어야 한다. 내용 보안 정책을 어긴 것도 여기 뜬다.
    assert ["401" in problem for problem in screen.problems] == [True], screen.problems
