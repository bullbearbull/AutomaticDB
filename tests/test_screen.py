"""진짜 브라우저로 화면을 써 본다.

`AUTOMATICDB_TEST_BROWSER`에 크롬 계열 브라우저의 실행 파일이나, 설치해 둔 크롬을 뜻하는
`chrome`을 적었을 때만 한다. 기기는 브라우저가 흉내 내는 것을 쓴다. `AUTOMATICDB_TEST_PICTURES`에
폴더를 적으면 화면을 그림으로 남긴다.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import CDPSession, FilePayload, Page, expect, sync_playwright

from automaticdb.postgres import LOADER_ROLE
from tests.conftest import KEEPER, WEB, Server, as_account
from tests.feeding import Piece, Program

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

    def kept(self, device: str) -> int:
        """이 기기에 든 패스키의 수."""
        found = self.devices.send("WebAuthn.getCredentials", {"authenticatorId": device})
        return len(found["credentials"])

    def fail_once(self, path: str) -> None:
        """이 주소를 다음에 한 번 부르면 서버가 답하지 못한 것으로 한다."""
        error = {
            "code": "unavailable",
            "message": "답하지 않습니다.",
            "what_to_do": "잠시 뒤에 하세요.",
        }
        self.page.route(
            f"{self.server.origin}{path}",
            lambda route: route.fulfill(status=503, json={"ok": False, "error": error}),
            times=1,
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


def start(screen: Screen) -> str:
    """첫 관리자로 등록하고, 쓴 기기를 돌려준다."""
    device = screen.plug("internal")
    screen.page.goto(f"{screen.server.origin}/")
    screen.page.get_by_label("설정 코드").fill(screen.server.setup_code())
    screen.page.get_by_label("이름", exact=True).fill("김관리")
    screen.button("기기 등록")
    screen.title("내 기기")
    return device


def csv(name: str, text: str) -> FilePayload:
    return {"name": name, "mimeType": "text/csv", "buffer": text.encode()}


def test_a_file_goes_in_through_the_screen(screen: Screen, tmp_path: Path) -> None:
    page = screen.page
    start(screen)
    screen.button("표")
    expect(page.get_by_role("row", name="발주내역")).to_be_visible()

    # 새 표를 만든다. 번호는 모두 지어낸 것이다.
    screen.button("넣기")
    expect(page.get_by_text("아직 넣은 것이 없습니다")).to_be_visible()
    # 너무 큰 파일은 보내기 전에 까닭을 알린다.
    large = tmp_path / "large.csv"
    large.write_bytes(b"a,b\n" + b"1,2\n" * 14_000_000)
    page.get_by_label("파일").set_input_files(large)
    screen.button("파일 읽기")
    expect(page.get_by_text("파일이 50MB를 넘습니다")).to_be_visible()
    text = (
        "사번,이름,주민등록번호,연락처,메모,입사일\n"
        "1,홍길동,900101-1234567,010-1234-5678,,2020-01-02\n"
        "2,김철수,851231-2345678,010-2222-3333,예전 번호 851231-2345678,2021-03-04\n"
        "3,<b>이영희</b>,770707-2111111,010-4444-5555,,2022-05-06\n"
        "4,박민수,880808-1222222,010-6666-7777,\n"
    )
    page.get_by_label("파일").set_input_files(csv("직원 명부.csv", text))
    screen.picture("7-넣기")
    screen.button("파일 읽기")
    screen.title("새 표로 만들기")
    expect(page.get_by_text("칸 수가 제목과 다른 행이 1개")).to_be_visible()
    expect(page.get_by_text("900101-1234567")).to_have_count(0)
    expect(page.get_by_label("사번 키")).to_be_checked()
    expect(page.get_by_label("주민등록번호 번호")).to_have_value("resident")
    expect(page.get_by_label("연락처 등급")).to_have_value("L2")
    expect(page.get_by_label("DB에서 쓸 이름(영어 소문자)")).to_have_value("jikwon_myeongbu")
    page.get_by_label("한 줄에 담긴 것").fill("직원 한 명")
    screen.picture("8-넣을 곳")
    # 답하지 않은 것이 있으면 넘어가지 않는다.
    screen.button("검사하기")
    expect(page.get_by_role("status")).to_contain_text("'메모' 열에 번호 모양이 있습니다")
    page.get_by_label("메모 번호").select_option("글 속의 번호만 가리기")
    screen.button("검사하기")
    expect(page.get_by_role("status")).to_contain_text("누구의 정보인지 고르세요")
    page.get_by_label("누구의 정보인가").select_option("'사번' 열이 누구인지 알려 줌")
    screen.button("검사하기")
    screen.title("검사한 결과")
    # 네 행 가운데 하나가 틀렸으니 알고 넣는지 확인한다.
    expect(page.get_by_role("button", name="넣기", exact=True).last).to_be_disabled()
    page.get_by_label("틀린 행이 5%를 넘습니다").check()
    page.get_by_text("넣지 않는 행의 줄 번호").click()
    expect(page.get_by_role("row", name="칸 수가 제목과 다른 행")).to_contain_text("5")
    screen.picture("9-검사한 결과")
    page.get_by_role("button", name="넣기", exact=True).last.click()
    screen.title("1번: 직원 명부.csv")
    screen.picture("10-넣은 뒤")

    # 가린 값만 보이고, 기기로 확인하면 원래 값이 보인다.
    screen.button("표 보기")
    screen.title("직원 명부")
    expect(page.get_by_text("한 줄에 담긴 것: 직원 한 명")).to_be_visible()
    row = page.get_by_role("row", name="김철수")
    expect(row).to_contain_text("[주민등록번호]")
    expect(row).to_contain_text("예전 번호 [주민등록번호]")
    expect(page.get_by_text("<b>이영희</b>")).to_be_visible()
    screen.picture("11-가린 표")
    screen.button("주민등록번호 원래 값 보기")
    expect(row).to_contain_text("851231-2345678")
    screen.picture("12-원래 값")

    # 같은 표에 다음 파일을 덮어쓴다. 처음 보는 열은 컬럼으로 더한다.
    screen.button("이 표에 넣기")
    expect(page.get_by_text("여는 열쇠를 아직 적어 두지 않았습니다")).to_be_visible()
    text = "사번,이름,부서\n2,김철수,영업\n5,최새롬,개발\n"
    page.get_by_label("파일").set_input_files(csv("부서.csv", text))
    expect(page.get_by_label("넣을 표")).to_have_value("jikwon_myeongbu")
    screen.button("파일 읽기")
    screen.title("직원 명부에 넣기")
    expect(page.get_by_text("처음 보는 열입니다")).to_be_visible()
    page.get_by_label("부서 넣을 컬럼").select_option("새 컬럼으로 더하기")
    screen.picture("13-다음 파일")
    screen.button("검사하기")
    screen.title("검사한 결과")
    screen.picture("14-다음 파일의 검사")
    screen.button("다시 검사하기")
    screen.title("검사한 결과")
    page.get_by_role("button", name="넣기", exact=True).last.click()
    screen.title("2번: 부서.csv")
    screen.button("표 보기")
    expect(page.get_by_role("row", name="김철수")).to_contain_text("영업")
    expect(page.get_by_role("row", name="김철수")).to_contain_text("010-2222-3333")
    expect(page.get_by_role("row", name="최새롬")).to_contain_text("개발")

    # 되돌리면 앞의 것이 나온다.
    screen.button("넣기")
    screen.title("넣기")
    screen.picture("15-넣은 기록")
    page.get_by_role("row", name="부서.csv").get_by_role("button", name="자세히").click()
    screen.button("되돌리기")
    screen.button("정말 되돌리기")
    expect(page.get_by_role("status")).to_contain_text("되돌렸습니다")
    expect(page.get_by_text("되돌림")).to_be_visible()
    screen.button("표")
    page.get_by_role("row", name="직원 명부").get_by_role("button", name="열기").click()
    expect(page.get_by_role("row", name="최새롬")).to_have_count(0)
    expect(page.get_by_role("row", name="김철수")).not_to_contain_text("영업")
    assert screen.problems == []


def test_a_table_is_changed_through_the_screen(screen: Screen) -> None:
    page = screen.page
    laptop = start(screen)
    page.get_by_label("새 기기의 이름").fill("보안 키")
    screen.button("더하기")
    screen.title("새 기기 등록")
    screen.plug("usb")
    screen.touch(laptop, yes=False)
    screen.button("새 기기로 확인")
    screen.title("내 기기")
    screen.touch(laptop, yes=True)

    screen.button("넣기")
    text = "번호,거래처,금액\nA-1,가나,1200\nA-2,다라,3400\n"
    page.get_by_label("파일").set_input_files(csv("발주.csv", text))
    screen.button("파일 읽기")
    page.get_by_label("누구의 정보인가").select_option("사람의 정보가 없음")
    screen.button("검사하기")
    screen.title("검사한 결과")
    page.get_by_role("button", name="넣기", exact=True).last.click()
    screen.button("표 보기")

    screen.button("표 바꾸기")
    screen.title("발주 바꾸기")
    page.get_by_label("설명").fill("거래처에 낸 발주")
    screen.button("뜻 바꾸기")
    expect(page.get_by_role("status")).to_contain_text("바꿨습니다")
    screen.picture("16-표 바꾸기")
    page.get_by_role("row", name="geumaek").get_by_role("button", name="바꾸기").click()
    screen.title("발주의 금액")
    page.get_by_label("단위").fill("원")
    page.get_by_label("등급").select_option("해당 없음")
    screen.button("뜻 바꾸기")
    expect(page.get_by_role("status")).to_contain_text("바꿨습니다")
    page.get_by_label("DB 이름", exact=True).fill("amount")
    screen.button("DB 이름 바꾸기")
    expect(page.get_by_role("status")).to_contain_text("바꿨습니다")
    page.get_by_label("타입").select_option("날짜")
    screen.button("타입 바꾸기")
    expect(page.get_by_role("status")).to_contain_text("먼저 바꾼 뒤에")
    screen.picture("17-컬럼 바꾸기")

    # 숨기고 되살린다.
    screen.button("숨기기")
    screen.title("발주 바꾸기")
    # 바꾼 기록에는 남는다.
    row = page.get_by_role("row", name="amount")
    expect(row.get_by_role("button", name="바꾸기")).to_have_count(0)
    expect(row.first).to_contain_text("숨김")
    page.get_by_label("컬럼의 이름").fill("메모")
    page.get_by_label("컬럼의 DB 이름").fill("memo")
    screen.button("컬럼 더하기")
    expect(page.get_by_role("row", name="memo").first).to_be_visible()
    screen.button("표")
    expect(page.get_by_role("heading", name="숨긴 것")).to_be_visible()
    screen.picture("18-숨긴 것")
    expect(page.get_by_role("button", name="아주 지우기")).to_be_disabled()
    screen.button("되살리기")
    expect(page.get_by_role("heading", name="숨긴 것")).to_have_count(0)
    # 한 줄에 담긴 것은 적지 않아도 표가 된다.
    row = page.get_by_role("row", name="발주 (balju)")
    expect(row.get_by_role("cell", name="-", exact=True)).to_be_visible()
    row.get_by_role("button", name="열기").click()
    expect(page.get_by_role("columnheader", name="금액 (원)")).to_be_visible()
    expect(page.get_by_text("거래처에 낸 발주")).to_be_visible()
    seen = [re.findall(r"status of (\d+)", problem) for problem in screen.problems]
    assert seen == [["400"]], screen.problems


def second_device(screen: Screen, first: str) -> str:
    """기기를 하나 더 등록하고 돌려준다."""
    page = screen.page
    page.get_by_label("새 기기의 이름").fill("보안 키")
    screen.button("더하기")
    screen.title("새 기기 등록")
    second = screen.plug("usb")
    screen.touch(first, yes=False)
    screen.button("새 기기로 확인")
    screen.title("내 기기")
    screen.touch(first, yes=True)
    return second


def test_what_a_program_sends_is_settled_through_the_screen(screen: Screen) -> None:
    page, server = screen.page, screen.server
    second_device(screen, start(screen))

    # 넣기 전용 토큰은 부를 표의 이름을 적어 발급한다.
    screen.button("토큰")
    page.get_by_label("이름", exact=True).fill("공시 수집")
    expect(page.get_by_label("프로그램이 부르는 표의 이름")).to_be_hidden()
    page.get_by_label("쓰임").select_option("넣기 전용")
    expect(page.get_by_text("볼 수 있는 표", exact=True)).to_be_hidden()
    screen.button("발급")
    expect(page.get_by_role("status")).to_contain_text("표의 이름을 하나 이상")
    page.get_by_label("프로그램이 부르는 표의 이름").fill("filings, companies")
    screen.picture("19-넣기 전용 토큰")
    screen.button("발급")
    token = page.locator("#token")
    expect(token).to_contain_text("adb_")
    program = Program(server, {"Authorization": f"Bearer {token.inner_text()}"})
    expect(page.get_by_role("row", name="공시 수집")).to_contain_text("넣기 전용")
    expect(page.get_by_role("row", name="공시 수집")).to_contain_text("filings")

    # 처음 온 자료는 새 표로 만든다. 보낸 글자를 HTML로 읽지 않아야 한다.
    screen.button("프로그램 자료")
    expect(page.get_by_text("아직 정한 자료가 없습니다")).to_be_visible()
    columns = ["rcept_no", "corp_name", "rcept_dt", "note"]
    rows = [(f"2026010100{i:04}", f"<b>회사 {i}</b>", "20260101", None) for i in range(200)]
    types = {
        "rcept_no": {"source_column": "접수번호"},
        "corp_name": {"source_column": "회사 이름"},
        "rcept_dt": {"source_column": "접수일"},
    }
    first = Piece("filings", columns, rows, ["rcept_no"], types=types)
    assert program.one(first)["state"] == "waiting"
    screen.button("프로그램 자료")
    screen.title("정해 주실 것이 1건 있습니다")
    expect(page.get_by_role("listitem")).to_contain_text("컬럼 4개의 이름과 타입은 채워 두었습니다")
    expect(page.get_by_role("row", name="filings")).to_contain_text("정해 주세요")
    screen.picture("20-프로그램 자료")
    screen.button("넣을 곳 정하기")
    screen.title("filings 넣을 곳 정하기")
    expect(page.locator(".tale")).to_contain_text("줄은 접수번호로 구분하고, 같은 것이 다시 오면")
    screen.picture("20-새 표의 문장")
    # 사람이 볼 것이 없는 컬럼은 접어 둔다.
    expect(page.get_by_label("rcept_no 키")).to_have_count(0)
    page.get_by_text("채워 둔 컬럼 4개와 DB 이름 보기").click()
    expect(page.get_by_label("rcept_no 키")).to_be_checked()
    expect(page.get_by_label("rcept_no 이름")).to_have_value("접수번호")
    expect(page.get_by_label("넣는 방법")).to_have_value("upsert")
    page.get_by_label("표의 이름").fill("공시")
    page.get_by_label("한 줄에 담긴 것").fill("공시 한 건")
    page.get_by_label("note 넣기").uncheck()
    expect(page.get_by_label("note 이름")).to_be_disabled()
    screen.picture("21-새 표로 받기")
    screen.button("표를 만들고 받기")
    expect(page.get_by_text("고르세요. 사람의 정보가 없는 것도 답입니다.")).to_be_visible()
    expect(page.get_by_label("누구의 정보인가")).to_be_focused()
    page.get_by_label("누구의 정보인가").select_option("사람의 정보가 없음")
    screen.button("표를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    screen.title("정할 것이 없습니다")
    expect(page.get_by_role("row", name="공시")).to_contain_text("보내기를 기다리는 중")
    assert program.one(first)["state"] == "loaded"
    screen.button("프로그램 자료")
    expect(page.get_by_role("row", name="공시 collector")).to_contain_text("들어감")
    expect(page.get_by_text("조각 1개, 200행을 받았습니다")).to_be_visible()
    screen.picture("21-정할 것이 없을 때")
    screen.button("표")
    page.get_by_role("row", name="공시 (filings)").get_by_role("button", name="열기").click()
    expect(page.get_by_text("<b>회사 3</b>")).to_be_visible()

    # 쓰지 않을 자료의 물음은 치운다.
    program.one(Piece("companies", ["corp_code"], [("1",)], ["corp_code"]))
    screen.button("프로그램 자료")
    screen.button("치우기")
    expect(page.get_by_role("status")).to_contain_text("치웠습니다")
    screen.title("정할 것이 없습니다")

    # 처음 보는 컬럼이 오면 멈추고, 정하면 이어진다.
    wider = Piece(
        "filings", [*columns, "market"], [(*r, "K") for r in rows], ["rcept_no"], types=types
    )
    assert program.one(wider)["reasons"] == ["new_columns"]
    screen.button("프로그램 자료")
    expect(page.get_by_role("listitem")).to_contain_text("처음 보는 컬럼이 왔습니다: market")
    # 보낸 쪽이 이름을 적지 않은 컬럼은 바로 더하지 않는다.
    expect(page.get_by_role("button", name="더하고 받기")).to_have_count(0)
    screen.button("컬럼 정하기")
    expect(page.get_by_label("넣을 표")).to_have_value("filings")
    expect(page.get_by_label("market 넣을 컬럼")).to_have_value("+")
    page.get_by_text("나머지 컬럼 4개 보기").click()
    expect(page.get_by_label("note 넣을 컬럼")).to_have_value("")
    expect(page.get_by_label("rcept_no 넣을 컬럼")).to_have_value("rcept_no")
    page.get_by_label("market 이름").fill("시장")
    page.get_by_label("market 등급").select_option("해당 없음")
    screen.picture("22-처음 보는 컬럼")
    screen.button("이대로 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    answer = program.one(wider)
    assert (answer["state"], answer["report"]["changed"]) == ("loaded", 200)

    # 숨긴 컬럼은 그대로 두면 자리가 남는다.
    def set_hidden(when: str) -> None:
        change = f"UPDATE catalog.column_entry SET hidden_at = {when} WHERE name = 'market'"
        assert as_account(server, KEEPER, "schema_writer", change).returncode == 0

    set_hidden("now()")
    screen.button("프로그램 자료")
    page.get_by_role("row", name="공시 collector").get_by_role("button", name="바꾸기").click()
    expect(page.get_by_text("숨긴 컬럼에 넣던 것입니다")).to_have_count(1)
    screen.button("이대로 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    set_hidden("NULL")
    screen.button("프로그램 자료")
    page.get_by_role("row", name="공시 collector").get_by_role("button", name="바꾸기").click()
    expect(page.get_by_label("market 넣을 컬럼")).to_have_value("market")

    # 틀린 행이 많은 조각은 멈추고, 사람이 보고 넣기로 한다.
    some = [(r[0], "고친 이름", *r[2:]) for r in wider.rows[:5]]
    wrong = Piece(
        "filings",
        wider.columns,
        [*some, (None, "키 없음", "20260101", None, "K")],
        ["rcept_no"],
        types=types,
    )
    assert program.one(wrong)["reasons"] == ["too_many_wrong"]
    screen.button("프로그램 자료")
    row = page.get_by_role("row", name="틀린 행이 5%를 넘습니다")
    screen.picture("23-멈춘 조각")
    row.get_by_role("button", name="자세히").click()
    screen.title("3번 조각: filings")
    page.get_by_text("넣지 않는 행의 줄 번호").click()
    expect(page.get_by_role("row", name="rcept_no")).to_contain_text("6")
    screen.picture("24-멈춘 조각 자세히")
    screen.button("그래도 넣기")
    expect(page.get_by_role("status")).to_contain_text("넣기로 했습니다")
    expect(page.get_by_text("다시 보내면 들어갑니다")).to_have_count(2)
    assert program.one(wrong)["state"] == "loaded"

    # 번호가 있으면 그 컬럼에서 정하게 한다. 번호는 지어낸 것이다.
    numbers = Piece(
        "filings",
        columns,
        [("1", "900101-1234567", "20260102", None)],
        ["rcept_no"],
        types=types,
    )
    assert program.one(numbers)["reasons"] == ["numbers_found"]
    screen.button("프로그램 자료")
    row = page.get_by_role("row", name="주민등록번호나 카드번호")
    row.get_by_role("button", name="자세히").click()
    expect(page.get_by_role("button", name="그래도 넣기")).to_have_count(0)
    screen.button("번호를 어떻게 할지 고르기")
    screen.title("filings 넣을 곳 정하기")
    question = page.get_by_label("주민등록번호나 카드번호와 같은 모양이 있습니다: corp_name")
    screen.button("이대로 받기")
    expect(page.get_by_text("'corp_name' 컬럼에 번호 모양이 있습니다")).to_be_visible()
    expect(question).to_be_focused()
    screen.button("프로그램 자료")
    page.get_by_role("row", name="주민등록번호나 카드번호").get_by_role("button").click()
    screen.button("받지 않기")
    expect(page.get_by_role("status")).to_contain_text("받지 않기로 했습니다")
    expect(page.get_by_role("heading", name="멈춘 조각")).to_have_count(0)

    # 수집 하나를 통째로 되돌린다.
    # `note`는 넣지 않기로 했으니 오지 않아도 알리지 않는다.
    last = Piece("filings", columns, [("2", "나라", None, None)], ["rcept_no"], types=types)
    assert program.one(last)["state"] == "loaded"
    screen.button("프로그램 자료")
    expect(page.get_by_text("오지 않은 컬럼: market")).to_be_visible()
    row = page.get_by_role("row", name=wrong.run_id)
    row.get_by_role("button", name="되돌리기").click()
    screen.picture("25-최근의 수집")
    screen.button("정말 되돌리기")
    expect(page.get_by_role("status")).to_contain_text("1개를 되돌렸습니다")
    expect(page.get_by_role("row", name=wrong.run_id)).to_contain_text("되돌림 1")
    screen.button("표")
    page.get_by_role("row", name="공시 (filings)").get_by_role("button", name="열기").click()
    expect(page.get_by_text("<b>회사 3</b>")).to_be_visible()
    assert screen.problems == []


def connect(screen: Screen, *targets: str) -> Program:
    """기기를 둘 등록하고, 이 표들에 넣기만 하는 토큰을 프로그램에 준다."""
    page = screen.page
    second_device(screen, start(screen))
    screen.button("토큰")
    page.get_by_label("이름", exact=True).fill("수집")
    page.get_by_label("쓰임").select_option("넣기 전용")
    page.get_by_label("프로그램이 부르는 표의 이름").fill(", ".join(targets))
    screen.button("발급")
    token = page.locator("#token").inner_text()
    return Program(screen.server, {"Authorization": f"Bearer {token}"})


def test_many_new_sources_are_settled_together(screen: Screen) -> None:
    page = screen.page
    names = ("companies", "filings", "statements", "notes", "owners")
    program = connect(screen, *names)
    person = {"corp_name": {"pii_types": ["name"]}}
    # 앞의 여섯 자리가 생일이 되는, 회사의 번호이다.
    companies = Piece(
        "companies", ["corp_code", "jurir_no"], [("1", "9001011234567")], ["corp_code"]
    )
    filings = Piece("filings", ["no", "corp_name"], [("1", "가")], ["no"], types=person)
    statements = Piece(
        "statements", ["firm", "year", "amount"], [("1", "2025", "7")], ["firm", "year"], "replace"
    )
    notes = Piece("notes", ["body"], [("글",)], [], "append")
    owners = Piece("owners", ["no"], [("1",)], ["no"])
    everything = [companies, filings, statements, notes, owners]
    assert {one["reasons"][0] for one in program.send(*everything)} == {"new_table"}

    # 여럿이어도 한 건으로 묻고, 한 화면에서 한 번에 답한다.
    screen.button("프로그램 자료")
    screen.title("정해 주실 것이 1건 있습니다")
    expect(page.get_by_role("listitem")).to_contain_text("처음 온 자료 5가지")
    screen.picture("31-여러 자료가 처음 왔을 때")
    screen.button("넣을 곳 정하기")
    screen.title("처음 온 자료 5가지 넣을 곳 정하기")
    block = {name: page.get_by_role("group", name=name) for name in names}
    screen.picture("32-여러 자료를 한 번에 정하기")

    # 쓰지 않을 것은 치우고, 나중에 정할 것은 뺀다. 나머지에 적은 것은 남는다.
    whose = "누구의 정보인가"
    block["companies"].get_by_label(whose).select_option("nobody")
    block["owners"].get_by_role("button", name="치우기").click()
    screen.title("처음 온 자료 4가지 넣을 곳 정하기")
    page.get_by_role("checkbox", name="notes").uncheck()
    expect(block["notes"].get_by_label(whose)).to_be_hidden()
    expect(block["companies"].get_by_label(whose)).to_have_value("nobody")

    # 개인정보라고 표시해 온 자료에는 추측이라고 적고 먼저 골라 둔다. 한 번에 적는 답이 덮지 않는다.
    expect(block["filings"]).to_contain_text("추측해서 골라 두었습니다")
    page.get_by_label("누구의 정보인지 한 번에 답하기").select_option("모두 사람의 정보가 없음")
    expect(block["statements"].get_by_label(whose)).to_have_value("nobody")
    expect(block["filings"].get_by_label(whose)).to_have_value("no_column")
    expect(block["filings"]).to_contain_text("표시한 컬럼이 있습니다: corp_name")
    screen.button("표 3개를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("아직 답하지 않은 것이 있습니다")
    expect(block["companies"].get_by_text("'jurir_no' 컬럼에 번호 모양이 있습니다")).to_be_visible()
    screen.picture("33-답이 빈 곳")
    block["companies"].get_by_label("같은 모양이 있습니다: jurir_no").select_option(
        "그런 번호가 아님"
    )

    # 함께 받는 자료끼리 맞지 않으면 보내기 전에 알린다.
    block["statements"].get_by_text("DB 이름 보기").click()
    block["statements"].get_by_label("DB에서 쓸 이름").fill("filings")
    screen.button("표 3개를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("서로 맞지 않는 자료가 있어")
    expect(
        block["statements"].get_by_text("'filings'에서도 같은 이름의 표(filings)를 만듭니다")
    ).to_be_visible()
    # 하나라도 안 되면 모두 그대로 두고, 그 자료 옆에 까닭을 적는다.
    block["statements"].get_by_label("DB에서 쓸 이름").fill("Statements")
    screen.button("표 3개를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("'statements' 때문에")
    screen.picture("34-하나 때문에 모두 그대로")
    block["statements"].get_by_label("DB에서 쓸 이름").fill("statements")
    screen.button("표 3개를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    screen.title("정해 주실 것이 1건 있습니다")
    expect(page.get_by_role("listitem")).to_contain_text("notes")

    # 다시 보내면 묻지 않고 들어간다.
    answers = program.send(companies, filings, statements)
    assert {one["state"] for one in answers} == {"loaded"}
    # 서버가 한 번 거절했다.
    (refused,) = screen.problems
    assert "400" in refused


def test_names_and_answers_stay_as_the_person_left_them(screen: Screen) -> None:
    page = screen.page
    program = connect(screen, "firms", "people", "notes", "races")
    whose = "누구의 정보인가"

    # 줄바꿈이 든 이름은 다듬어 채운다. 물어보는 칸은 이름의 끝이 같은 다른 컬럼으로 가지 않는다.
    types = {"corp_no": {"source_column": "회사\n번호 "}}
    firms = Piece("firms", ["id", "corp_no", "no"], [("1", "x", "9001011234567")], ["id"])
    firms.types = types
    program.one(firms)
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    page.get_by_label("같은 모양이 있습니다: no").select_option("컬럼마다 따로 정하기")
    expect(page.get_by_label("no 번호", exact=True)).to_be_focused()
    expect(page.get_by_label("corp_no 이름")).to_have_value("회사 번호")
    page.get_by_label("no 번호", exact=True).select_option("그런 번호가 아님")
    page.get_by_label(whose).select_option("no_column")
    screen.button("표를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    assert program.one(firms)["state"] == "loaded"

    # 따로 고른 답은 한 번에 적는 답이 덮지 않고, 다른 표를 골라 보고 돌아와도 적은 것이 남는다.
    names = ("people", "notes", "races")
    program.send(*(Piece(one, ["no", "memo"], [("1", "x")], ["no"]) for one in names))
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    block = {name: page.get_by_role("group", name=name) for name in names}
    block["people"].get_by_label(whose).select_option("no_column")
    every = page.get_by_label("누구의 정보인지 한 번에 답하기")
    every.select_option("모두 사람의 정보가 있지만, 누구인지 알려 주는 컬럼이 없음")
    every.select_option("모두 사람의 정보가 없음")
    expect(block["people"].get_by_label(whose)).to_have_value("no_column")
    expect(block["notes"].get_by_label(whose)).to_have_value("nobody")
    block["people"].get_by_text("DB 이름 보기").click()
    block["people"].get_by_label("표의 이름").fill("사람")
    block["people"].get_by_label("memo 넣기").uncheck()
    block["people"].get_by_label("넣을 표").select_option("firms")
    expect(block["people"].get_by_label("memo 넣을 컬럼")).to_be_visible()
    block["people"].get_by_label("넣을 표").select_option("새 표")
    expect(block["people"].get_by_label("표의 이름")).to_have_value("사람")
    expect(block["people"].get_by_label("memo 넣기")).not_to_be_checked()
    expect(block["people"].get_by_label(whose)).to_have_value("no_column")
    screen.button("표 3개를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")

    # 브라우저가 쓰는 이름과 같은 컬럼도 처음 보는 컬럼이다.
    types = {"constructor": {"source_column": "제조사"}}
    program.one(Piece("races", ["no", "constructor"], [("1", "x")], ["no"], types=types))
    screen.button("프로그램 자료")
    expect(page.get_by_role("listitem")).to_contain_text("제조사(constructor)")
    screen.button("컬럼 정하기")
    expect(page.get_by_label("constructor 넣을 컬럼")).to_have_value("+")
    screen.button("프로그램 자료")
    screen.button("더하고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    assert screen.problems == []


def test_datasets_of_one_table_agree_before_they_are_sent(screen: Screen) -> None:
    page = screen.page
    program = connect(screen, "firms")
    types = {"price": {"type": "bigint"}}

    def piece(dataset: str, *row: str) -> Piece:
        columns = ["no", "memo", "price", "note"][: len(row)]
        return Piece(dataset, columns, [row], ["no"], target="firms", types=types)

    program.one(piece("base", "1", "x", "5"))
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    page.get_by_label("누구의 정보인가").select_option("no_column")
    screen.button("표를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")

    # 같은 컬럼의 번호에 다르게 답하면 어느 것과 다른지 알린다. 번호는 지어낸 것이다.
    program.send(
        piece("a", "2", "900101-1234567", "5", "x"), piece("b", "3", "9001011234567", "5", "x")
    )
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    block = {name: page.get_by_role("group", name=name, exact=True) for name in "ab"}
    expect(block["b"].get_by_label("넣을 표")).to_have_value("firms")
    block["a"].get_by_label("같은 모양이 있습니다").select_option("번호를 가려서 넣기")
    block["b"].get_by_label("같은 모양이 있습니다").select_option("그런 번호가 아님")
    block["b"].get_by_label("note 넣을 컬럼").select_option("넣지 않음")
    screen.button("자료 2가지 받기")
    expect(block["b"].get_by_text("'a'에서는 같은 표의 'memo' 컬럼에 든 번호를")).to_be_visible()
    screen.picture("38-서로 맞지 않는 답")
    block["b"].get_by_label("같은 모양이 있습니다").select_option("번호를 가려서 넣기")
    # 같은 컬럼을 둘이 더할 수도 없다.
    block["b"].get_by_label("note 넣을 컬럼").select_option("새 컬럼으로 더하기")
    screen.button("자료 2가지 받기")
    expect(block["b"].get_by_text("같은 표에 'note' 컬럼을 더합니다")).to_be_visible()
    block["b"].get_by_label("note 넣을 컬럼").select_option("넣지 않음")
    screen.button("자료 2가지 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")

    # 글자가 아닌 컬럼에는 가리는 단추를 내지 않는다.
    amount = piece("a", "4", "x", "9001011234567")
    assert program.one(amount)["columns"] == ["price"]
    screen.button("프로그램 자료")
    expect(page.get_by_role("listitem")).to_contain_text("멈췄습니다: price.")
    expect(page.get_by_role("button", name="가려서 넣기")).to_have_count(0)
    screen.button("하나씩 정하기")
    question = page.get_by_label("같은 모양이 있습니다: price")
    expect(question.locator("option", has_text="가려서 넣기")).to_be_disabled()
    question.select_option("그런 번호가 아님")
    screen.button("이대로 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    expect(page.get_by_text("다시 보내면 처음부터 다시 검사합니다")).to_be_visible()
    assert program.one(amount)["state"] == "loaded"
    assert screen.problems == []


def test_what_stops_later_is_answered_on_the_list(screen: Screen) -> None:
    page = screen.page
    program = connect(screen, "firms")
    columns = ["no", "name", "memo"]

    def firms(*rows: tuple[str | None, ...], also: str = "", source: str = "") -> Piece:
        types = {also: {"source_column": source}} if source else {}
        wide = [*columns, also] if also else columns
        return Piece("firms", wide, list(rows), ["no"], types=types)

    first = firms(("1", "가", None))
    program.one(first)
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    page.get_by_label("표의 이름").fill("회사")
    page.get_by_label("누구의 정보인가").select_option("no_column")
    screen.button("표를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    assert program.one(first)["state"] == "loaded"

    # 이름을 적어 보낸 새 컬럼은 단추 하나로 더한다.
    wider = firms(("1", "가", None, "K"), also="market", source="시장")
    assert program.one(wider)["reasons"] == ["new_columns"]
    screen.button("프로그램 자료")
    expect(page.get_by_role("listitem")).to_contain_text("시장(market)")
    screen.picture("35-새 컬럼")
    screen.button("더하고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    assert program.one(wider)["state"] == "loaded"
    screen.button("표")
    page.get_by_role("row", name="회사").get_by_role("button", name="열기").click()
    expect(page.get_by_role("columnheader", name="시장")).to_be_visible()

    # 번호의 모양이 나오면 멈추고, 목록에서 답한다. 번호는 지어낸 것이다.
    named = firms(("2", "나 900101-1234567", None))
    noted = firms(("3", "다", "9001011234567"))
    for piece, column in ((named, "name"), (noted, "memo")):
        assert program.one(piece)["columns"] == [column]
        screen.button("프로그램 자료")
        expect(page.get_by_role("listitem")).to_contain_text(
            f"나온 컬럼이 있어 멈췄습니다: {column}."
        )
        expect(page.get_by_role("heading", name="회사가 들어오다 멈췄습니다")).to_be_visible()
        if column == "name":
            screen.picture("36-번호의 모양이 나왔을 때")
            screen.button("가려서 넣기")
        else:
            # 가리지 않기로 하는 것은 한 번 더 묻는다.
            screen.button("그런 번호가 아님")
            expect(page.get_by_text("가리지 않고 그대로 저장합니다")).to_be_visible()
            screen.picture("37-가리지 않기 전에 다시 묻기")
            screen.button("그만두기")
            screen.button("그런 번호가 아님")
            screen.button("정말 그런 번호가 아님")
        expect(page.get_by_role("status")).to_contain_text("정했습니다")
        screen.title("정할 것이 없습니다")
        assert program.one(piece)["state"] == "loaded"
    kept = as_account(
        screen.server,
        WEB,
        LOADER_ROLE,
        "SELECT string_agg(name || coalesce(memo, ''), ',') FROM business.firms",
    ).stdout
    assert "9001011234567" in kept and "1234567" not in kept.replace("9001011234567", "")
    assert screen.problems == []


def test_groups_are_replaced_through_the_screen(screen: Screen) -> None:
    page, server = screen.page, screen.server
    program = connect(screen, "deals")
    columns, keys = ("area", "month", "price"), ("area", "month")
    rows = [("종로", "01", str(n)) for n in range(300)]

    def deals(count: int, mode: str = "replace") -> Piece:
        return Piece("deals", columns, rows[:count], keys, mode)

    # 묶음을 가르는 컬럼은 키가 아니고, 글자로 꼭 넣는다.
    first = deals(300)
    assert program.one(first)["reasons"] == ["new_table"]
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    screen.title("deals 넣을 곳 정하기")
    expect(page.get_by_label("넣는 방법")).to_have_value("replace")
    expect(page.get_by_text("area, month의 값이 같은 줄을 한 묶음으로 보고")).to_be_visible()
    page.get_by_text("채워 둔 컬럼 3개와 DB 이름 보기").click()
    expect(page.get_by_label("area 넣기")).to_be_disabled()
    expect(page.get_by_label("month 타입")).to_be_disabled()
    expect(page.get_by_label("price 키")).to_be_disabled()
    page.get_by_label("표의 이름").fill("거래")
    page.get_by_label("누구의 정보인가").select_option("사람의 정보가 없음")
    screen.picture("26-묶음마다 바꾸기")
    # 다른 방법을 고르면, 보내는 쪽과 다르다고 알린다.
    page.get_by_label("넣는 방법").select_option("append")
    expect(page.get_by_text("다시 보낸 행이 겹쳐 쌓일 수 있습니다")).to_be_visible()
    page.get_by_label("넣는 방법").select_option("replace")
    screen.button("표를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    row = page.get_by_role("row", name="거래")
    expect(row).to_contain_text("묶음마다 바꾸기 (area, month)")
    assert program.one(first)["state"] == "loaded"

    # 많이 지우는 조각은 멈추고, 몇 행을 지우는지 보고 넣기로 한다.
    fewer = deals(100)
    assert program.one(fewer)["reasons"] == ["too_many_deleted"]
    screen.button("프로그램 자료")
    row = page.get_by_role("row", name="모두 200행을 지웁니다")
    row.get_by_role("button", name="자세히").click()
    screen.picture("27-많이 지우는 조각")
    screen.button("그래도 넣기")
    expect(page.get_by_role("status")).to_contain_text("넣기로 했습니다")
    assert program.one(fewer)["report"]["deleted"] == 200
    screen.button("프로그램 자료")
    cells = page.get_by_role("row", name=fewer.run_id).get_by_role("cell")
    expect(cells.nth(5)).to_have_text("200")

    # 바뀐 행만 보내게 되면, 쓸 수 있는 방법을 골라 주지 않고 묻는다.
    assert program.one(deals(1, "upsert"))["reasons"] == ["mode_changed"]
    screen.button("프로그램 자료")
    expect(page.get_by_role("listitem")).to_contain_text("이번에는 바뀐 행만 보냈습니다")
    screen.button("다시 정하기")
    expect(page.get_by_label("넣는 방법")).to_have_value("")
    screen.button("이대로 받기")
    expect(page.get_by_text("넣는 방법을 고르세요")).to_be_visible()
    screen.button("프로그램 자료")

    # 되돌리면 지운 행이 돌아온다.
    page.get_by_role("row", name=fewer.run_id).get_by_role("button", name="되돌리기").click()
    screen.button("정말 되돌리기")
    expect(page.get_by_role("status")).to_contain_text("1개를 되돌렸습니다")
    left = as_account(server, WEB, LOADER_ROLE, "SELECT count(*) FROM business.deals")
    assert left.stdout.strip() == "300"
    assert screen.problems == []


def test_choices_that_keep_data_coming_are_made_at_once(screen: Screen) -> None:
    page = screen.page
    program = connect(screen, "accounts")
    columns = ("firm", "receipt", "name", "amount", "before")

    def accounts(receipt: str, before: str = "") -> Piece:
        # 앞의 여섯 자리가 생일이 되는 열세 자리 금액이다.
        amounts = ["9001011234567", *map(str, range(299))]
        rows = [("1", receipt, f"계정 {n}", a, before or a) for n, a in enumerate(amounts)]
        return Piece("accounts", columns, rows, ("firm",), "replace")

    # 금액은 그런 번호가 아니라고, 표를 만들 때 함께 정한다.
    first = accounts("r1", "0")
    assert program.one(first)["reasons"] == ["new_table"]
    screen.button("프로그램 자료")
    screen.button("넣을 곳 정하기")
    # 처음 온 행에 번호의 모양이 있으면, 확정한 뒤에 멈추지 않게 여기에서 함께 묻는다.
    question = page.get_by_label("주민등록번호나 카드번호와 같은 모양이 있습니다: amount")
    expect(question).to_have_value("")
    question.select_option("컬럼마다 따로 정하기")
    expect(page.get_by_label("amount 번호")).to_have_value("")
    page.get_by_label("amount 번호").select_option("그런 번호가 아님")
    expect(question).to_have_value("keep")
    page.get_by_label("before 타입").select_option("numeric")
    page.get_by_label("before 번호").select_option("주민등록번호 가리기")
    expect(page.get_by_label("before 타입")).to_be_disabled()
    expect(page.get_by_label("before 타입")).to_have_value("text")
    expect(page.get_by_label("before 등급")).to_have_value("L3")
    # 가리지 않기로 되돌리면 앞에 고른 타입과 등급으로 돌아간다.
    page.get_by_label("before 번호").select_option("아직 답하지 않음")
    expect(page.get_by_label("before 타입")).to_have_value("numeric")
    expect(page.get_by_label("before 등급")).to_have_value("")
    page.get_by_label("before 타입").select_option("text")
    expect(page.get_by_label("firm 번호").locator("option")).to_have_count(2)
    expect(page.get_by_label("receipt 새로 낼 때마다 달라짐")).not_to_be_checked()
    expect(page.get_by_label("firm 새로 낼 때마다 달라짐")).to_be_hidden()
    page.get_by_label("표의 이름").fill("재무제표")
    page.get_by_label("누구의 정보인가").select_option("사람의 정보가 없음")
    screen.picture("28-번호와 달라지는 컬럼 정하기")
    screen.button("표를 만들고 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    assert program.one(first)["state"] == "loaded"

    # 답하지 않은 컬럼에서 나오면, 멈춘 조각에서 바로 정한다.
    assert program.one(accounts("r1"))["columns"] == ["before"]
    screen.button("프로그램 자료")
    page.get_by_role("row", name="주민등록번호나 카드번호").get_by_role("button").click()
    screen.button("번호를 어떻게 할지 고르기")
    question = page.get_by_label("주민등록번호나 카드번호와 같은 모양이 있습니다: before")
    question.select_option("컬럼마다 따로 정하기")
    expect(page.get_by_label("before 번호")).to_be_focused()
    expect(page.get_by_label("amount 번호")).to_be_hidden()
    page.get_by_label("before 번호").select_option("그런 번호가 아님")
    # 넣을 컬럼을 바꾸면 답이 따라가지 않는다.
    page.get_by_label("before 넣을 컬럼").select_option("넣지 않음")
    page.get_by_label("before 넣을 컬럼").select_option("before (before)")
    expect(page.get_by_label("before 번호")).to_have_value("")
    page.get_by_label("before 번호").select_option("그런 번호가 아님")
    screen.button("이대로 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")

    # 접수번호만 달라진 것은 찾아 권한다. 정하면 다음부터 묻지 않는다.
    again = accounts("r2", "0")
    assert program.one(again)["reasons"] == ["too_many_deleted"]
    screen.button("프로그램 자료")
    row = page.get_by_role("row", name="컬럼(receipt)을 빼고 보면 0행만 없어지거나 바뀝니다")
    row.get_by_role("button", name="자세히").click()
    screen.picture("29-접수번호만 달라진 조각")
    screen.button("달라져도 묻지 않을 컬럼 정하기")
    expect(page.get_by_label("receipt 새로 낼 때마다 달라짐")).to_be_checked()
    page.get_by_text("나머지 컬럼 4개 보기").click()
    expect(page.get_by_label("name 새로 낼 때마다 달라짐")).not_to_be_checked()
    screen.picture("30-달라지는 컬럼 정하기")
    # 넣을 표를 바꿔 보고 돌아와도, 뺀 것은 다시 골라지지 않는다.
    page.get_by_label("receipt 새로 낼 때마다 달라짐").uncheck()
    page.get_by_label("넣을 표").select_option("새 표")
    expect(page.get_by_label("표의 이름")).to_be_visible()
    page.get_by_label("넣을 표").select_option("accounts")
    expect(page.get_by_label("receipt 넣을 컬럼")).to_be_visible()
    expect(page.get_by_label("receipt 새로 낼 때마다 달라짐")).not_to_be_checked()
    page.get_by_label("receipt 새로 낼 때마다 달라짐").check()
    screen.button("이대로 받기")
    expect(page.get_by_role("status")).to_contain_text("정했습니다")
    for piece in (again, accounts("r3", "0")):
        assert program.one(piece)["report"]["deleted"] == 300
    # 정한 것은 다시 열어도 남아 있다.
    screen.button("프로그램 자료")
    page.get_by_role("row", name="재무제표 collector · accounts").get_by_role(
        "button", name="바꾸기"
    ).click()
    expect(page.get_by_label("receipt 새로 낼 때마다 달라짐")).to_be_checked()

    # 모두 비어서 온 컬럼은 달라지는 컬럼이라고 권하지 않는다.
    empty = accounts("r4", "0")
    empty.rows = [(*row[:3], None, row[4]) for row in empty.rows]
    assert "missing_columns" in program.one(empty)["reasons"]
    screen.button("프로그램 자료")
    page.get_by_role("row", name="모두 비어서 온 컬럼이 있습니다(amount)").get_by_role(
        "button", name="자세히"
    ).click()
    expect(page.get_by_role("button", name="그래도 넣기")).to_be_visible()
    expect(page.get_by_role("button", name="달라져도 묻지 않을")).to_have_count(0)
    assert screen.problems == []


def test_the_number_of_devices_is_chosen_on_the_screen(screen: Screen) -> None:
    page, server = screen.page, screen.server
    first = start(screen)
    expect(page.get_by_text("쓸 수 있는 기기가 하나뿐입니다")).to_be_visible()
    # 처음에는 하나로 된다. 더 많은 수는 기기를 등록한 뒤에 고를 수 있다.
    screen.button("설정")
    screen.title("설정")
    count = page.get_by_label("필요한 기기 수")
    save = page.get_by_role("button", name="바꾸기", exact=True)
    expect(count).to_have_value("1")
    expect(save).to_be_disabled()
    expect(page.get_by_text("엄격하게 관리하려면 2개 이상을 권합니다")).to_be_visible()
    expect(page.get_by_text("기기 하나로 토큰 발급, 표 숨기기와 지우기")).to_be_visible()
    expect(count.locator("option").nth(1)).to_be_disabled()
    screen.picture("31-처음 설정")
    # 하나뿐이어도 다시 들어오면 표부터 보인다.
    page.reload()
    screen.title("표")

    screen.button("기기")
    second = second_device(screen, first)
    screen.touch(second, yes=False)
    screen.button("설정")
    count.select_option("2")
    screen.picture("32-올리기")
    save.click()
    expect(page.get_by_role("status")).to_have_text("바꿨습니다.")
    expect(count).to_have_value("2")
    expect(page.get_by_text("(보안 키 등)가 2개 이상")).to_be_visible()

    # 하나를 지우면 모자란다. 무엇을 할 수 있는지 알리고, 화면에서는 낮추지 못한다.
    screen.button("기기")
    page.get_by_role("row", name="보안 키").get_by_role("button", name="지우기").click()
    expect(page.get_by_text("쓸 수 있는 기기가 2개 이상일 때 할 수 있습니다")).to_be_visible()
    screen.picture("33-모자란 기기")
    page.reload()
    screen.title("내 기기")
    screen.button("설정")
    expect(page.get_by_text("automaticdb change-devices 1")).to_be_visible()
    count.select_option("1")
    expect(save).to_be_disabled()
    screen.picture("34-모자란 설정")
    screen.button("막기")
    expect(page.get_by_role("status")).to_contain_text("기기가 2개 이상일 때 할 수 있습니다")
    assert server.command("change-devices", "1").returncode == 0
    screen.button("설정")
    expect(count).to_have_value("1")
    expect(page.get_by_text("automaticdb change-devices 1")).to_have_count(0)
    seen = [re.findall(r"status of (\d+)", problem) for problem in screen.problems]
    assert seen == [["409"]], screen.problems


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
    label = page.get_by_label("기기의 이름")
    # 쓸 수 없는 이름은 기기에 묻기 전에 알린다. 기기에 쓰지 못할 패스키가 남지 않는다.
    label.fill("회사 맥북 👩\u200d💻")
    screen.button("기기 등록")
    expect(page.get_by_role("status")).to_contain_text("쓸 수 없는 이름입니다")
    assert screen.kept(laptop) == 0
    label.fill("<img src=x onerror=alert(1)>")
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
    assert screen.kept(key) == 1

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
    # 발급한 뒤에 목록을 받지 못해도 토큰은 보여 준다. 다시 받을 수 없기 때문이다.
    screen.fail_once("/v1/tables")
    screen.button("발급")
    expect(page.get_by_role("status")).to_contain_text("잠시 뒤에")
    token = page.locator("#token")
    expect(token).to_contain_text("adb_")
    text = token.inner_text()
    screen.picture("4-토큰")
    headers = {"Authorization": f"Bearer {text}"}
    assert server.send("/v1/tables", headers=headers)[0] == 200
    # 서버가 답하지 않을 때 열었으면 다시 해 볼 수 있다. 다시 열면 토큰은 보이지 않는다.
    screen.fail_once("/v1/health")
    page.reload()
    screen.title("열지 못했습니다")
    screen.button("다시 시도")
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
    screen.title("표")

    # 화면의 글자는 이 서버가 준 글꼴로 그린다.
    fonts = "document.fonts.ready.then(() => [...document.fonts].map((font) => font.status))"
    assert page.evaluate(fonts) == ["loaded"] * 4

    assert {url.split("/")[2] for url in screen.requests} == {
        f"127.0.0.1:{server.port}",
        f"localhost:{server.port}",
    }
    # 위에서 일부러 낸 것 말고는 알린 잘못이 없어야 한다. 내용 보안 정책을 어긴 것도 여기 뜬다.
    seen = [re.findall(r"status of (\d+)", problem) for problem in screen.problems]
    assert seen == [["400"], ["503"], ["503"], ["401"]], screen.problems


def test_more_than_a_thousand_wrong_rows_on_screen(screen: Screen) -> None:
    page = screen.page
    start(screen)
    screen.button("넣기")

    # 좋은 행 열 개, 칸 수가 다른 행 1,005개, 좋은 행 열 개를 차례로 둔다.
    # 제목이 첫 줄이라 틀린 행은 12번째 줄부터 1,016번째 줄까지다.
    good = [f"{number},이름{number}" for number in range(1, 11)]
    wrong = ["틀린행"] * 1005
    rest = [f"{number},이름{number}" for number in range(11, 21)]
    text = "\n".join(["번호,이름", *good, *wrong, *rest]) + "\n"
    page.get_by_label("파일").set_input_files(csv("틀린 행.csv", text))
    screen.button("파일 읽기")
    screen.title("새 표로 만들기")

    # 검사 전 화면의 개수와 줄 번호가 맞는지 본다. 서버는 앞부분만 보낸다.
    expect(page.get_by_text("틀린 행.csv: 1,025행, 2열")).to_be_visible()
    expect(
        page.get_by_text(
            "칸 수가 제목과 다른 행이 1,005개 있습니다"
            "(줄 번호 가운데 처음 10개 12, 13, 14, 15, 16, 17, 18, 19, 20, 21). "
            "값이 옆 칸으로 밀렸을 수 있어 이 행은 넣지 않습니다. "
            "아래에는 처음 5개만 보입니다."
        )
    ).to_be_visible()
    shown = page.locator("table").first.locator("tbody tr").all_inner_texts()
    assert shown == [f"{line}\t틀린행" for line in range(12, 17)]

    page.get_by_label("누구의 정보인가").select_option("사람의 정보가 없음")
    screen.button("검사하기")
    screen.title("검사한 결과")

    # 검사한 결과의 개수가 모두 맞는지 본다.
    report = ["읽은 행", "1,025", "더하는 행", "20", "넣지 않음: 칸 수가 제목과 다른 행", "1,005"]
    assert page.locator("dl > *").all_inner_texts() == report
    # 줄 번호는 처음 1,000개만 오고, 12번째 줄부터 1,011번째 줄까지다.
    page.get_by_text("넣지 않는 행의 줄 번호 1,005개 가운데 처음 1,000개").click()
    table = page.locator("table")
    assert table.locator("thead th").all_inner_texts() == ["파일의 줄", "까닭", "컬럼"]
    lines = table.locator("tbody tr").all_inner_texts()
    assert lines == [f"{line}\t칸 수가 제목과 다른 행\t-" for line in range(12, 1012)]

    page.get_by_label("틀린 행이 5%를 넘습니다").check()
    page.get_by_role("button", name="넣기", exact=True).last.click()
    screen.title("1번: 틀린 행.csv")

    # 넣은 뒤에도 개수와 줄 번호가 같은지 본다.
    assert page.locator("dl > *").all_inner_texts() == report
    page.get_by_text("넣지 않는 행의 줄 번호 1,005개 가운데 처음 1,000개").click()
    assert page.locator("table tbody tr").all_inner_texts() == lines

    # 넣은 기록의 틀린 행 수도 맞는지 본다.
    screen.button("넣기")
    screen.title("넣기")
    cells = page.get_by_role("row", name="틀린 행.csv").locator("td").all_inner_texts()
    assert cells[0] == "1"
    assert cells[3:7] == ["20", "0", "0", "1,005"]
    assert screen.problems == []
