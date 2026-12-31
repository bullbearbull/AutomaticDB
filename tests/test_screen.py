"""진짜 브라우저로 화면을 써 본다.

`AUTOMATICDB_TEST_BROWSER`에 크롬 계열 브라우저의 실행 파일이나, 설치해 둔 크롬을 뜻하는
`chrome`을 적었을 때만 한다. 기기는 브라우저가 흉내 내는 것을 쓴다. `AUTOMATICDB_TEST_PICTURES`에
폴더를 적으면 화면을 그림으로 남긴다.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import CDPSession, FilePayload, Page, Route, expect, sync_playwright

import automaticdb
from automaticdb.ai.model import pick, total_memory
from automaticdb.postgres import LOADER_ROLE
from tests import fake_llama
from tests.conftest import DEDICATED, KEEPER, WEB, Server, as_account
from tests.fake_shop import Shelf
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
def browse(request: pytest.FixtureRequest) -> Iterator[Callable[[Server], Screen]]:
    """켜 둔 서버를 볼 브라우저를 연다. 언어는 따로 정하지 않으면 한국어이다."""
    with sync_playwright() as playwright:
        chosen = {"channel": "chrome"} if BROWSER == "chrome" else {"executable_path": BROWSER}
        browser = playwright.chromium.launch(**chosen)
        locale: str = getattr(request, "param", "ko-KR")

        def look(server: Server) -> Screen:
            page = browser.new_page(locale=locale, viewport={"width": 1100, "height": 800})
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
            return one

        yield look
        browser.close()


@pytest.fixture
def screen(new_server: Callable[[], Server], browse: Callable[[Server], Screen]) -> Screen:
    """지어낸 자료를 넣은 서버와 그것을 볼 브라우저."""
    server = new_server()
    server.start()
    assert server.command("sample").returncode == 0
    return browse(server)


def start(screen: Screen) -> str:
    """첫 관리자로 등록하고, 쓴 기기를 돌려준다."""
    device = screen.plug("internal")
    screen.page.goto(f"{screen.server.origin}/")
    screen.title("사용할 언어를 선택하세요")
    screen.button("다음")
    enroll(screen, screen.server.setup_code())
    screen.button("다음")
    screen.button("다음")
    screen.button("나중에")
    screen.button("다음")
    screen.button("시작하기")
    screen.title("표")
    screen.button("패스키")
    screen.title("패스키")
    return device


def enroll(screen: Screen, code: str) -> None:
    """처음 설정 창에서 첫 관리자로 등록한다."""
    screen.title("관리자 등록")
    screen.page.get_by_label("설정 코드").fill(code)
    screen.page.get_by_label("이름", exact=True).fill("김관리")
    screen.button("패스키 등록")
    screen.title("변경에 필요한 패스키 수를 정하세요")


def csv(name: str, text: str) -> FilePayload:
    return {"name": name, "mimeType": "text/csv", "buffer": text.encode()}


def test_a_file_goes_in_through_the_screen(screen: Screen, tmp_path: Path) -> None:
    page = screen.page
    start(screen)
    screen.button("표")
    expect(page.get_by_role("row", name="발주내역")).to_be_visible()

    # 새 표를 만든다. 번호는 모두 지어낸 것이다.
    screen.button("파일 가져오기")
    expect(page.get_by_text("아직 가져온 파일이 없습니다")).to_be_visible()
    # 너무 큰 파일은 보내기 전에 까닭을 알린다.
    large = tmp_path / "large.csv"
    large.write_bytes(b"a,b\n" + b"1,2\n" * 14_000_000)
    page.get_by_label("파일").set_input_files(large)
    screen.button("파일 불러오기")
    expect(page.get_by_text("파일이 50MB를 넘습니다")).to_be_visible()
    # 틀린 행의 보기는 앞부분만 오므로, 그것이 전부가 아니라고 알린다.
    page.get_by_label("파일").set_input_files(csv("밀린 줄.csv", "a,b\n" + "1,2\n" * 9 + "3\n" * 6))
    screen.button("파일 불러오기")
    expect(page.get_by_text("다른 행이 6개 있습니다")).to_contain_text("처음 5개만 표시합니다")
    screen.button("파일 가져오기")
    text = (
        "사번,이름,주민등록번호,연락처,메모,입사일\n"
        "1,홍길동,900101-1234567,010-1234-5678,,2020-01-02\n"
        "2,김철수,851231-2345678,010-2222-3333,예전 번호 851231-2345678,2021-03-04\n"
        "3,<b>이영희</b>,770707-2111111,010-4444-5555,,2022-05-06\n"
        "4,박민수,880808-1222222,010-6666-7777,\n"
    )
    page.get_by_label("파일").set_input_files(csv("직원 명부.csv", text))
    screen.picture("7-넣기")
    screen.button("파일 불러오기")
    screen.title("새 표 만들기")
    expect(page.get_by_text("칸 수가 제목과 다른 행이 1개")).to_be_visible()
    expect(page.get_by_text("900101-1234567")).to_have_count(0)
    expect(page.get_by_label("사번 키")).to_be_checked()
    expect(page.get_by_label("주민등록번호 번호 처리")).to_have_value("resident")
    expect(page.get_by_label("연락처 민감도")).to_have_value("L2")
    expect(page.get_by_label("DB 이름(영문 소문자)")).to_have_value("jikwon_myeongbu")
    page.get_by_label("행 단위").fill("직원 한 명")
    screen.picture("8-넣을 곳")
    # 답하지 않은 것이 있으면 넘어가지 않는다.
    screen.button("저장 전 검사")
    expect(page.get_by_role("status")).to_contain_text(
        "'메모' 컬럼에 주민등록번호나 카드번호로 보이는 값이 있습니다"
    )
    page.get_by_label("메모 번호 처리").select_option("텍스트에 포함된 번호만 가리기")
    screen.button("저장 전 검사")
    expect(page.get_by_role("status")).to_contain_text("개인정보 포함 여부를 선택하세요")
    page.get_by_label("개인정보 포함 여부").select_option(
        "개인정보 있음, '사번' 컬럼으로 누구인지 구분"
    )
    screen.button("저장 전 검사")
    screen.title("검사 결과")
    # 네 행 가운데 하나가 틀렸으니 알고 넣는지 확인한다.
    expect(page.get_by_role("button", name="저장", exact=True)).to_be_disabled()
    page.get_by_label("오류가 있는 행이 5%를 넘습니다").check()
    page.get_by_text("저장하지 않는 행").click()
    expect(page.get_by_role("row", name="칸 수가 제목과 다름")).to_contain_text("5")
    screen.picture("9-검사한 결과")
    screen.button("저장")
    screen.title("1번: 직원 명부.csv")
    screen.picture("10-넣은 뒤")

    # 가린 값만 보이고, 기기로 확인하면 원래 값이 보인다.
    screen.button("표 보기")
    screen.title("직원 명부")
    expect(page.get_by_text("행 단위: 직원 한 명")).to_be_visible()
    row = page.get_by_role("row", name="김철수")
    expect(row).to_contain_text("[주민등록번호]")
    expect(row).to_contain_text("예전 번호 [주민등록번호]")
    expect(page.get_by_text("<b>이영희</b>")).to_be_visible()
    screen.picture("11-가린 표")
    screen.button("주민등록번호 원래 값 보기")
    expect(row).to_contain_text("851231-2345678")
    screen.picture("12-원래 값")

    # 같은 표에 다음 파일을 덮어쓴다. 처음 보는 열은 컬럼으로 더한다.
    screen.button("이 표에 파일 가져오기")
    expect(page.get_by_text("암호화 키를 아직 백업하지 않았습니다")).to_be_visible()
    text = "사번,이름,부서\n2,김철수,영업\n5,최새롬,개발\n"
    page.get_by_label("파일").set_input_files(csv("부서.csv", text))
    expect(page.get_by_label("저장할 표")).to_have_value("jikwon_myeongbu")
    screen.button("파일 불러오기")
    screen.title("직원 명부에 저장")
    expect(page.get_by_text("처음 보는 컬럼입니다")).to_be_visible()
    page.get_by_label("부서 저장할 컬럼").select_option("새 컬럼으로 추가")
    screen.picture("13-다음 파일")
    screen.button("저장 전 검사")
    screen.title("검사 결과")
    screen.picture("14-다음 파일의 검사")
    screen.button("다시 검사")
    screen.title("검사 결과")
    screen.button("저장")
    screen.title("2번: 부서.csv")
    screen.button("표 보기")
    expect(page.get_by_role("row", name="김철수")).to_contain_text("영업")
    expect(page.get_by_role("row", name="김철수")).to_contain_text("010-2222-3333")
    expect(page.get_by_role("row", name="최새롬")).to_contain_text("개발")

    # 되돌리면 앞의 것이 나온다.
    screen.button("파일 가져오기")
    screen.title("파일 가져오기")
    screen.picture("15-넣은 기록")
    page.get_by_role("row", name="부서.csv").get_by_role("button", name="자세히").click()
    screen.button("되돌리기")
    screen.button("되돌리기")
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
    page.get_by_label("새 패스키 이름").fill("보안 키")
    screen.button("패스키 추가")
    screen.title("새 패스키 등록")
    screen.plug("usb")
    screen.touch(laptop, yes=False)
    screen.button("새 패스키 등록하기")
    screen.title("패스키")
    screen.touch(laptop, yes=True)

    screen.button("파일 가져오기")
    text = "번호,거래처,금액\nA-1,가나,1200\nA-2,다라,3400\n"
    page.get_by_label("파일").set_input_files(csv("발주.csv", text))
    screen.button("파일 불러오기")
    page.get_by_label("개인정보 포함 여부").select_option("개인정보 없음")
    screen.button("저장 전 검사")
    screen.title("검사 결과")
    screen.button("저장")
    screen.button("표 보기")

    screen.button("표 설정")
    screen.title("발주 설정")
    page.get_by_label("설명").fill("거래처에 낸 발주")
    page.get_by_role("button", name="저장", exact=True).first.click()
    expect(page.get_by_role("status")).to_contain_text("저장했습니다")
    screen.picture("16-표 바꾸기")
    page.get_by_role("row", name="geumaek").get_by_role("button", name="수정").click()
    screen.title("발주의 금액")
    page.get_by_label("단위").fill("원")
    page.get_by_label("민감도").select_option("일반")
    screen.button("저장")
    expect(page.get_by_role("status")).to_contain_text("저장했습니다")
    page.get_by_label("DB 이름", exact=True).fill("amount")
    screen.button("DB 이름 변경")
    expect(page.get_by_role("status")).to_contain_text("저장했습니다")
    page.get_by_label("타입").select_option("날짜")
    screen.button("타입 변경")
    expect(page.get_by_role("status")).to_contain_text("먼저 바꾼 뒤")
    screen.picture("17-컬럼 바꾸기")

    # 숨기고 되살린다.
    screen.button("숨기기")
    screen.title("발주 설정")
    # 바꾼 기록에는 남는다.
    row = page.get_by_role("row", name="amount")
    expect(row.get_by_role("button", name="수정")).to_have_count(0)
    expect(row.first).to_contain_text("숨김")
    page.get_by_label("컬럼 이름").fill("메모")
    page.get_by_label("DB 이름").first.fill("memo")
    screen.button("컬럼 추가")
    expect(page.get_by_role("row", name="memo").first).to_be_visible()
    screen.button("표")
    expect(page.get_by_role("heading", name="숨긴 항목")).to_be_visible()
    screen.picture("18-숨긴 것")
    expect(page.get_by_role("button", name="영구 삭제")).to_be_disabled()
    screen.button("복원")
    expect(page.get_by_role("heading", name="숨긴 항목")).to_have_count(0)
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
    page.get_by_label("새 패스키 이름").fill("보안 키")
    screen.button("패스키 추가")
    screen.title("새 패스키 등록")
    second = screen.plug("usb")
    screen.touch(first, yes=False)
    screen.button("새 패스키 등록하기")
    screen.title("패스키")
    screen.touch(first, yes=True)
    return second


def test_what_a_program_sends_is_settled_through_the_screen(screen: Screen) -> None:
    page, server = screen.page, screen.server
    second_device(screen, start(screen))

    # 넣기 전용 토큰은 부를 표의 이름을 적어 발급한다.
    screen.button("토큰")
    page.get_by_label("이름", exact=True).fill("공시 수집")
    expect(page.get_by_label("프로그램이 보낼 표 이름")).to_be_hidden()
    page.get_by_label("용도").select_option("쓰기 전용")
    expect(page.get_by_text("조회할 수 있는 표", exact=True)).to_be_hidden()
    screen.button("발급")
    expect(page.get_by_role("status")).to_contain_text("표 이름을 하나 이상")
    page.get_by_label("프로그램이 보낼 표 이름").fill("filings, companies")
    screen.picture("19-넣기 전용 토큰")
    screen.button("발급")
    token = page.locator("#token")
    expect(token).to_contain_text("adb_")
    program = Program(server, {"Authorization": f"Bearer {token.inner_text()}"})
    expect(page.get_by_role("row", name="공시 수집")).to_contain_text("쓰기 전용")
    expect(page.get_by_role("row", name="공시 수집")).to_contain_text("filings")

    # 처음 온 자료는 새 표로 만든다. 보낸 글자를 HTML로 읽지 않아야 한다.
    screen.button("프로그램 연동")
    expect(page.get_by_text("아직 연동된 데이터가 없습니다")).to_be_visible()
    columns = ["rcept_no", "corp_name", "rcept_dt", "note"]
    rows = [(f"2026010100{i:04}", f"<b>회사 {i}</b>", "20260101", None) for i in range(200)]
    types = {
        "rcept_no": {"source_column": "접수번호"},
        "corp_name": {"source_column": "회사 이름"},
        "rcept_dt": {"source_column": "접수일"},
    }
    first = Piece("filings", columns, rows, ["rcept_no"], types=types)
    assert program.one(first)["state"] == "waiting"
    screen.button("프로그램 연동")
    screen.title("설정이 필요한 항목이 1건 있습니다")
    expect(page.get_by_role("listitem")).to_contain_text("filings 데이터를 추가할까요?")
    expect(page.get_by_role("listitem")).to_contain_text("이름과 타입을 자동으로 채웠습니다")
    expect(page.get_by_role("row", name="filings")).to_contain_text("설정 필요")
    screen.picture("20-프로그램 자료")
    screen.button("자세히 보기")
    screen.title("filings 저장 설정")
    expect(page.locator(".tale")).to_contain_text("접수번호마다 한 행씩 저장하고, 같은 행이 다시")
    screen.picture("20-새 표의 문장")
    # 사람이 볼 것이 없는 컬럼은 접어 둔다.
    expect(page.get_by_label("rcept_no 키")).to_have_count(0)
    page.get_by_text("컬럼 4개와 DB 이름 보기").click()
    expect(page.get_by_label("rcept_no 키")).to_be_checked()
    expect(page.get_by_label("rcept_no 이름")).to_have_value("접수번호")
    expect(page.get_by_label("저장 방식")).to_have_value("upsert")
    page.get_by_label("표 이름").fill("공시")
    # 행의 뜻은 키를 따라 채워 두고, 사람이 적으면 그대로 둔다.
    expect(page.get_by_label("행 단위")).to_have_value("접수번호마다 한 행")
    page.get_by_label("rcept_no 이름").fill("접수 번호")
    expect(page.get_by_label("행 단위")).to_have_value("접수 번호마다 한 행")
    page.get_by_label("행 단위").fill("공시 한 건")
    page.get_by_label("rcept_no 이름").fill("접수번호")
    expect(page.get_by_label("행 단위")).to_have_value("공시 한 건")
    page.get_by_label("note 저장").uncheck()
    expect(page.get_by_label("note 이름")).to_be_disabled()
    screen.picture("21-새 표로 받기")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    screen.title("설정할 항목이 없습니다")
    expect(page.get_by_role("row", name="공시")).to_contain_text("수신 대기")
    assert program.one(first)["state"] == "loaded"
    screen.button("프로그램 연동")
    expect(page.get_by_role("row", name="공시 collector")).to_contain_text("정상")
    expect(page.get_by_text("전송 1건으로 행 200개를 받았습니다")).to_be_visible()
    screen.picture("21-정할 것이 없을 때")
    screen.button("표")
    page.get_by_role("row", name="공시 (filings)").get_by_role("button", name="열기").click()
    expect(page.get_by_text("<b>회사 3</b>")).to_be_visible()

    # 쓰지 않을 자료의 물음은 치운다.
    program.one(Piece("companies", ["corp_code"], [("1",)], ["corp_code"]))
    screen.button("프로그램 연동")
    screen.button("무시")
    expect(page.get_by_role("status")).to_contain_text("무시했습니다")
    screen.title("설정할 항목이 없습니다")

    # 처음 보는 컬럼이 오면 멈추고, 정하면 이어진다.
    wider = Piece(
        "filings", [*columns, "market"], [(*r, "K") for r in rows], ["rcept_no"], types=types
    )
    assert program.one(wider)["reasons"] == ["new_columns"]
    screen.button("프로그램 연동")
    expect(page.get_by_role("listitem")).to_contain_text("새 컬럼이 있습니다: market")
    expect(page.get_by_role("button", name="컬럼 추가하고 받기")).to_be_visible()
    screen.button("컬럼 설정")
    expect(page.get_by_label("저장할 표")).to_have_value("filings")
    expect(page.get_by_label("market 저장할 컬럼")).to_have_value("+")
    page.get_by_text("나머지 컬럼 4개 보기").click()
    expect(page.get_by_label("note 저장할 컬럼")).to_have_value("")
    expect(page.get_by_label("rcept_no 저장할 컬럼")).to_have_value("rcept_no")
    page.get_by_label("market 이름").fill("시장")
    page.get_by_label("market 민감도").select_option("일반")
    screen.picture("22-처음 보는 컬럼")
    screen.button("설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    answer = program.one(wider)
    assert (answer["state"], answer["report"]["changed"]) == ("loaded", 200)

    # 숨긴 컬럼은 그대로 두면 자리가 남는다.
    def set_hidden(when: str) -> None:
        change = f"UPDATE catalog.column_entry SET hidden_at = {when} WHERE name = 'market'"
        assert as_account(server, KEEPER, "schema_writer", change).returncode == 0

    set_hidden("now()")
    screen.button("프로그램 연동")
    page.get_by_role("row", name="공시 collector").get_by_role("button", name="변경").click()
    expect(page.get_by_text("숨긴 컬럼에 저장하던 값입니다")).to_have_count(1)
    screen.button("설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    set_hidden("NULL")
    screen.button("프로그램 연동")
    page.get_by_role("row", name="공시 collector").get_by_role("button", name="변경").click()
    expect(page.get_by_label("market 저장할 컬럼")).to_have_value("market")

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
    screen.button("프로그램 연동")
    row = page.get_by_role("row", name="오류가 있는 행이 5%를 넘습니다")
    screen.picture("23-멈춘 조각")
    row.get_by_role("button", name="자세히").click()
    screen.title("3번 전송: filings")
    page.get_by_text("저장하지 않는 행").click()
    expect(page.get_by_role("row", name="rcept_no")).to_contain_text("6")
    screen.picture("24-멈춘 조각 자세히")
    screen.button("그대로 저장")
    expect(page.get_by_role("status")).to_contain_text("저장하기로 했습니다")
    expect(page.get_by_text("다시 보내면 저장됩니다")).to_have_count(2)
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
    screen.button("프로그램 연동")
    row = page.get_by_role("row", name="주민등록번호나 카드번호")
    row.get_by_role("button", name="자세히").click()
    expect(page.get_by_role("button", name="그대로 저장")).to_have_count(0)
    screen.button("번호 처리 방법 선택")
    screen.title("공시 저장 설정")
    question = page.get_by_label("corp_name 컬럼에 주민등록번호나 카드번호가")
    screen.button("설정 저장")
    expect(page.get_by_text("'corp_name' 컬럼의 번호 처리 방법을 선택하세요")).to_be_visible()
    expect(question).to_be_focused()
    screen.button("프로그램 연동")
    page.get_by_role("row", name="주민등록번호나 카드번호").get_by_role("button").click()
    screen.button("거부")
    expect(page.get_by_role("status")).to_contain_text("거부했습니다")
    expect(page.get_by_role("heading", name="보류된 데이터")).to_have_count(0)

    # 수집 하나를 통째로 되돌린다.
    # `note`는 넣지 않기로 했으니 오지 않아도 알리지 않는다.
    last = Piece("filings", columns, [("2", "나라", None, None)], ["rcept_no"], types=types)
    assert program.one(last)["state"] == "loaded"
    screen.button("프로그램 연동")
    expect(page.get_by_text("빠진 컬럼: market")).to_be_visible()
    row = page.get_by_role("row", name=wrong.run_id)
    row.get_by_role("button", name="되돌리기").click()
    screen.picture("25-최근의 수집")
    screen.button("모두 되돌리기")
    expect(page.get_by_role("status")).to_contain_text("1건을 되돌렸습니다")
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
    page.get_by_label("용도").select_option("쓰기 전용")
    page.get_by_label("프로그램이 보낼 표 이름").fill(", ".join(targets))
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
    screen.button("프로그램 연동")
    screen.title("설정이 필요한 항목이 1건 있습니다")
    expect(page.get_by_role("listitem")).to_contain_text("새 데이터 5종을 추가할까요?")
    expect(page.get_by_role("listitem")).to_contain_text("확인이 필요한 컬럼: jurir_no.")
    expect(page.get_by_role("listitem")).to_contain_text("개인정보로 분류하는 컬럼: corp_name.")
    # 답할 것이 있으면 보지 않고 추가할 수 없다.
    expect(page.get_by_role("button", name="모두 추가")).to_have_count(0)
    screen.picture("31-여러 자료가 처음 왔을 때")
    screen.button("확인하고 추가")
    screen.title("새 데이터 5종 저장 설정")
    block = {name: page.get_by_role("group", name=name) for name in names}
    screen.picture("32-여러 자료를 한 번에 정하기")

    # 쓰지 않을 것은 치우고, 나중에 정할 것은 뺀다. 나머지에 적은 것은 남는다.
    block["statements"].get_by_label("표 이름").fill("재무제표")
    block["owners"].get_by_role("button", name="무시").click()
    screen.title("새 데이터 4종 저장 설정")
    page.get_by_role("checkbox", name="notes").uncheck()
    expect(block["notes"].get_by_label("표 이름")).to_be_hidden()
    expect(block["statements"].get_by_label("표 이름")).to_have_value("재무제표")
    expect(block["filings"]).to_contain_text("분류하는 컬럼: corp_name (프로그램이 표시).")
    block["filings"].get_by_role("button", name="변경").click()
    expect(block["filings"].get_by_label("corp_name 민감도")).to_be_focused()
    expect(block["filings"].get_by_label("corp_name 민감도")).to_have_value("L2")
    screen.button("표 3개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("아직 선택하지 않은 항목이 있습니다")
    expect(
        block["companies"].get_by_text("'jurir_no' 컬럼의 번호 처리 방법을 선택하세요")
    ).to_be_visible()
    screen.picture("33-답이 빈 곳")
    block["companies"].get_by_label("jurir_no 컬럼에 주민등록번호나").select_option(
        "아니요, 그대로 저장"
    )

    # 함께 받는 자료끼리 맞지 않으면 보내기 전에 알린다.
    block["statements"].get_by_text("DB 이름 보기").click()
    block["statements"].get_by_label("DB 이름").fill("filings")
    screen.button("표 3개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("서로 맞지 않는 데이터가 있어")
    expect(
        block["statements"].get_by_text("'filings' 데이터도 같은 이름의 표(filings)를 만듭니다")
    ).to_be_visible()
    # 하나라도 안 되면 모두 그대로 두고, 그 자료 옆에 까닭을 적는다.
    block["statements"].get_by_label("DB 이름").fill("Statements")
    screen.button("표 3개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("'statements' 때문에")
    screen.picture("34-하나 때문에 모두 그대로")
    block["statements"].get_by_label("DB 이름").fill("statements")
    screen.button("표 3개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    screen.title("설정이 필요한 항목이 1건 있습니다")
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
    # 줄바꿈이 든 이름은 다듬어 채운다. 물어보는 칸은 이름의 끝이 같은 다른 컬럼으로 가지 않는다.
    types = {"corp_no": {"source_column": "회사\n번호 "}}
    firms = Piece("firms", ["id", "corp_no", "no"], [("1", "x", "9001011234567")], ["id"])
    firms.types = types
    program.one(firms)
    screen.button("프로그램 연동")
    screen.button("확인하고 추가")
    page.get_by_label("no 컬럼에 주민등록번호나").select_option("컬럼별로 선택")
    expect(page.get_by_label("no 번호 처리", exact=True)).to_be_focused()
    expect(page.get_by_label("corp_no 이름")).to_have_value("회사 번호")
    page.get_by_label("no 번호 처리", exact=True).select_option("가리지 않음(개인 번호가 아님)")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert program.one(firms)["state"] == "loaded"

    # 다른 표를 골라 보고 돌아와도 적은 것이 남는다.
    names = ("people", "notes", "races")
    program.send(*(Piece(one, ["no", "memo"], [("1", "x")], ["no"]) for one in names))
    screen.button("프로그램 연동")
    screen.button("자세히 보기")
    block = {name: page.get_by_role("group", name=name) for name in names}
    block["people"].get_by_text("DB 이름 보기").click()
    block["people"].get_by_label("표 이름").fill("사람")
    block["people"].get_by_label("memo 저장").uncheck()
    block["people"].get_by_label("no 민감도").select_option("L1")
    block["people"].get_by_label("저장할 표").select_option("firms")
    expect(block["people"].get_by_label("memo 저장할 컬럼")).to_be_visible()
    block["people"].get_by_label("저장할 표").select_option("새 표")
    expect(block["people"].get_by_label("표 이름")).to_have_value("사람")
    expect(block["people"].get_by_label("memo 저장")).not_to_be_checked()
    expect(block["people"].get_by_label("no 민감도")).to_have_value("L1")
    screen.button("표 3개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")

    # 브라우저가 쓰는 이름과 같은 컬럼도 처음 보는 컬럼이다.
    types = {"constructor": {"source_column": "제조사"}}
    program.one(Piece("races", ["no", "constructor"], [("1", "x")], ["no"], types=types))
    screen.button("프로그램 연동")
    expect(page.get_by_role("listitem")).to_contain_text("제조사 (constructor)")
    screen.button("컬럼 설정")
    expect(page.get_by_label("constructor 저장할 컬럼")).to_have_value("+")
    screen.button("프로그램 연동")
    screen.button("컬럼 추가하고 받기")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert screen.problems == []


def test_what_is_filled_in_is_added_at_once(screen: Screen) -> None:
    """설명 없이 온 자료도, 답할 것이 없으면 아무것도 적지 않고 추가한다. 번호는 지어낸 것이다."""
    page, server = screen.page, screen.server
    program = connect(screen, "people", "sales", "logs", "sensors", "twins")
    few = range(30)
    people = Piece(
        "people",
        ["id", "phone", "rrn"],
        [(f"P{n}", f"010-1234-{1000 + n}", f"x{n}") for n in few],
        ["id"],
        types={"rrn": {"source_column": "주민등록번호"}},
    )
    sales = Piece(
        "sales",
        ["no", "day", "amount"],
        [(f"S{n}", "2026-01-02", str(7**n % 10**11)) for n in few],
        ["no"],
    )
    logs = Piece("logs", ["body"], [(f"글 {n}",) for n in few], [], "append")
    first = [people, sales, logs]
    assert {one["reasons"][0] for one in program.send(*first)} == {"new_table"}

    screen.button("프로그램 연동")
    item = page.get_by_role("listitem")
    expect(item).to_contain_text("새 데이터 3종을 추가할까요?")
    # 올려 둔 보호는 누르기 전에 보인다.
    expect(item).to_contain_text("개인정보로 분류하는 컬럼: phone.")
    expect(item).to_contain_text("번호를 가려서 저장하는 컬럼: 주민등록번호.")
    screen.picture("41-한 번에 추가하기")
    screen.button("자세히 보기")
    block = {name: page.get_by_role("group", name=name) for name in ("people", "sales", "logs")}
    expect(block["people"]).to_contain_text("분류하는 컬럼: phone (자동 추정).")
    expect(block["logs"]).to_contain_text("키 없이 들어오는 순서대로 저장하고")
    block["sales"].get_by_text("DB 이름 보기").click()
    expect(block["sales"].get_by_label("day 타입")).to_have_value("date")
    expect(block["sales"].get_by_label("amount 타입")).to_have_value("bigint")
    screen.picture("42-채워 둔 것 자세히")
    screen.button("프로그램 연동")
    screen.button("모두 추가")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    screen.title("설정할 항목이 없습니다")
    assert {one["state"] for one in program.send(*first)} == {"loaded"}

    # 사람이 보지 않은 등급은 확인한 것과 섞이지 않는다.
    marks = as_account(
        server,
        WEB,
        LOADER_ROLE,
        "SELECT string_agg(name || ' ' || sensitivity || ' ' || sensitivity_status, ',' "
        "ORDER BY name) FROM catalog.column_entry "
        "WHERE name IN ('phone', 'rrn', 'day', 'body')",
    )
    assert marks.stdout.strip() == (
        "body L0 not_found,day L0 not_found,phone L2 detected,rrn L3 detected"
    )
    screen.button("표")
    page.get_by_role("row", name="people").get_by_role("button", name="열기").click()
    expect(page.get_by_text("x3", exact=True)).to_have_count(0)
    screen.button("표 설정")
    row = page.get_by_role("row", name="phone")
    expect(row).to_contain_text("개인정보(이름, 연락처 등) · 자동 분류")
    expect(page.get_by_role("row", name="id")).to_contain_text("일반 · 확인 전")
    screen.picture("43-자동으로 분류한 컬럼")
    row.get_by_role("button", name="수정").click()
    expect(page.get_by_text("저장하면 확인한 것으로 기록합니다")).to_be_visible()
    screen.button("저장")
    expect(page.get_by_role("status")).to_contain_text("저장했습니다")
    expect(page.get_by_text("저장하면 확인한 것으로 기록합니다")).to_have_count(0)

    # 같은 프로그램이 같은 이름으로 다시 보내면 앞에 정한 대로 채운다. 이름은 몰라도 된다.
    twins = [Piece(one, ["no", "phone"], [("1", None)], ["no"], target="twins") for one in "ab"]
    program.send(*twins)
    screen.button("프로그램 연동")
    expect(item).to_contain_text("개인정보로 분류하는 컬럼: phone.")
    # 채워 둔 대로 추가할 수 없으면 화면을 열어 까닭을 적는다.
    screen.button("모두 추가")
    screen.title("새 데이터 2종 저장 설정")
    expect(page.get_by_role("status")).to_contain_text("서로 맞지 않는 데이터가 있어")
    expect(page.get_by_text("phone (이전 데이터와 동일)")).to_have_count(2)
    page.get_by_role("checkbox", name="b", exact=True).uncheck()
    screen.button("표 1개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    # 이미 있는 표에 넣는 것도 보고 정한다.
    screen.button("추가")
    screen.title("b 저장 설정")
    expect(page.get_by_role("status")).to_contain_text("같은 이름의 표가 이미 있는")
    screen.button("설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")

    # 금액으로 보여도 답을 먼저 고르지 않고, 그렇게 보인다고만 적는다.
    amounts = [str(3**n) for n in range(1, 25)] + [str(5 * 10**12 + n) for n in range(20)]
    shaped = Piece("sensors", ["price"], [(one,) for one in [*amounts, "9001011234567"]], [])
    shaped.mode = "append"
    program.one(shaped)
    screen.button("프로그램 연동")
    expect(page.get_by_role("button", name="추가", exact=True)).to_have_count(0)
    screen.button("확인하고 추가")
    question = page.get_by_label("price 컬럼에 주민등록번호나")
    expect(question).to_have_value("")
    expect(page.get_by_text("금액으로 보이는 컬럼: price")).to_be_visible()
    screen.picture("44-번호인지 묻기")
    screen.button("표 만들고 연동 시작")
    expect(question).to_be_focused()
    question.select_option("아니요, 그대로 저장")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert program.one(shaped)["state"] == "loaded"
    assert screen.problems == []


def test_what_came_after_the_list_was_drawn_is_looked_at_again(screen: Screen) -> None:
    page = screen.page
    program = connect(screen, "people")
    program.one(Piece("people", ["id", "tel"], [("1", None)], ["id"]))
    screen.button("프로그램 연동")
    item = page.get_by_role("listitem")
    expect(item).not_to_contain_text("개인정보로 분류하는 컬럼")
    # 누르기 전에 온 것이 채워 둔 값을 바꿨으면, 바뀐 것을 보인 뒤에 추가한다.
    piece = Piece("people", ["id", "tel"], [("2", "010-0000-0000")], ["id"])
    program.one(piece)
    screen.button("추가")
    status = page.get_by_role("status")
    expect(status).to_contain_text("미리 입력한 값이 달라졌습니다")
    expect(item).to_contain_text("개인정보로 분류하는 컬럼: tel.")

    # 폼을 열어 둔 사이이면 적은 것을 지우지 않고 알린다.
    screen.button("자세히 보기")
    program.one(Piece("people", ["id", "tel", "memo"], [("3", None, "글")], ["id"]))
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_text("목록을 다시 열어 바뀐 값을 확인하세요")).to_be_visible()
    screen.button("프로그램 연동")

    # 보이는 것이 그대로이면 다시 묻지 않는다.
    program.one(Piece("people", ["id", "tel"], [(str(n), str(n)) for n in range(30)], ["id"]))
    screen.button("추가")
    expect(status).to_contain_text("설정했습니다")
    assert program.one(piece)["state"] == "loaded"


def test_datasets_of_one_table_agree_before_they_are_sent(screen: Screen) -> None:
    page = screen.page
    program = connect(screen, "firms")
    types = {"price": {"type": "bigint"}}

    def piece(dataset: str, *row: str) -> Piece:
        columns = ["no", "memo", "price", "note"][: len(row)]
        return Piece(dataset, columns, [row], ["no"], target="firms", types=types)

    program.one(piece("base", "1", "x", "5"))
    screen.button("프로그램 연동")
    screen.button("자세히 보기")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")

    # 같은 컬럼의 번호에 다르게 답하면 어느 것과 다른지 알린다. 번호는 지어낸 것이다.
    program.send(
        piece("a", "2", "900101-1234567", "5", "x"), piece("b", "3", "9001011234567", "5", "x")
    )
    screen.button("프로그램 연동")
    screen.button("확인하고 추가")
    block = {name: page.get_by_role("group", name=name, exact=True) for name in "ab"}
    expect(block["b"].get_by_label("저장할 표")).to_have_value("firms")
    block["a"].get_by_label("memo 컬럼에").select_option("예, 가려서 저장")
    block["b"].get_by_label("memo 컬럼에").select_option("아니요, 그대로 저장")
    block["b"].get_by_label("note 저장할 컬럼").select_option("저장 안 함")
    screen.button("데이터 2종 설정 저장")
    expect(block["b"].get_by_text("'a' 데이터에서는 같은 표의 'memo' 컬럼에")).to_be_visible()
    screen.picture("38-서로 맞지 않는 답")
    block["b"].get_by_label("memo 컬럼에").select_option("예, 가려서 저장")
    # 같은 컬럼을 둘이 더할 수도 없다.
    block["b"].get_by_label("note 저장할 컬럼").select_option("새 컬럼으로 추가")
    screen.button("데이터 2종 설정 저장")
    expect(block["b"].get_by_text("같은 표에 'note' 컬럼을 추가합니다")).to_be_visible()
    block["b"].get_by_label("note 저장할 컬럼").select_option("저장 안 함")
    screen.button("데이터 2종 설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")

    # 글자가 아닌 컬럼에는 가리는 단추를 내지 않는다.
    amount = piece("a", "4", "x", "9001011234567")
    assert program.one(amount)["columns"] == ["price"]
    screen.button("프로그램 연동")
    expect(page.get_by_role("listitem")).to_contain_text("보류했습니다: price.")
    expect(page.get_by_role("button", name="가려서 저장")).to_have_count(0)
    screen.button("컬럼별로 선택")
    question = page.get_by_label("price 컬럼에 주민등록번호나")
    expect(question.locator("option", has_text="가려서 저장")).to_be_disabled()
    question.select_option("아니요, 그대로 저장")
    screen.button("설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    expect(page.get_by_text("다시 보내면 처음부터 다시 검사합니다")).to_be_visible()
    assert program.one(amount)["state"] == "loaded"
    assert screen.problems == []


def test_what_a_program_describes_is_shown(screen: Screen) -> None:
    """이름과 뜻을 미리 알린 데이터. 번호가 아니라는 설명은 보여 주기만 하고, 답은 사람이 한다."""
    page = screen.page
    names = ("company", "statement", "news")
    program = connect(screen, *names)
    corp = "법인등록번호는\n\n회사의 번호입니다."
    money = {"type": "bigint", "unit": "원", "replacement": "keep", "reason": "금액입니다."}
    company = {
        "dataset": "company",
        "label": "기업 개황",
        "row_meaning": "회사 하나",
        "columns": [
            {"name": "corp_code", "label": "고유번호", "description": "회사마다 하나씩 붙는 번호"},
            {"name": "jurir_no", "label": "법인등록번호", "replacement": "keep", "reason": corp},
            {"name": "ceo_nm", "label": "대표자", "sensitivity": "L2"},
            {"name": "capital", "label": "자본금", **money},
        ],
    }
    statement = {
        "dataset": "statement",
        "label": "재무제표",
        "renewed": ["rcept_no"],
        "columns": [
            {"name": "firm", "label": "회사"},
            {"name": "rcept_no", "label": "접수번호"},
            {"name": "amount", "label": "당기 금액", **money},
        ],
    }
    assert program.describe(company, statement)[0] == 200
    pieces = [
        Piece(
            "company",
            ["corp_code", "jurir_no", "ceo_nm", "capital"],
            [("1", "9001011234567", "가", "500")],
            ["corp_code"],
        ),
        Piece("statement", ["firm", "rcept_no", "amount"], [("1", "R1", "7")], ["firm"], "replace"),
        # 자바스크립트에 늘 있는 이름의 컬럼도 설명이 없으면 묻지 않는다.
        Piece("news", ["no", "body", "constructor"], [("1", "글", "가")], ["no"]),
    ]
    program.send(*pieces)

    screen.button("프로그램 연동")
    item = page.get_by_role("listitem")
    expect(item).to_contain_text("기업 개황, news, 재무제표.")
    expect(item).to_contain_text("보이는 값이 있어 확인이 필요한 컬럼: 법인등록번호.")
    # 번호의 모양이 아직 나오지 않았어도, 뒤에 멈추기 쉬운 컬럼은 처음에 함께 묻는다.
    expect(item).to_contain_text("개인 번호인지 확인이 필요한 컬럼: 자본금, 당기 금액.")
    expect(item).to_contain_text("비어도 확인 없이 저장하는 컬럼: 재무제표의 접수번호.")
    expect(page.get_by_role("row", name="기업 개황")).to_contain_text("collector · company")
    screen.picture("44-설명을 보낸 데이터")
    screen.button("확인하고 추가")
    block = {name: page.get_by_role("group", name=name) for name in ("기업 개황", "재무제표")}
    expect(block["기업 개황"].get_by_label("표 이름")).to_have_value("기업 개황")
    # 까닭이 있어도 번호로 보이는 값이 나온 컬럼은 따로 묻고, 줄을 바꿔 적은 까닭은 한 줄로 보인다.
    expect(block["기업 개황"]).to_contain_text("값이 있는 컬럼: 법인등록번호 (jurir_no).")
    told = "프로그램의 설명 (법인등록번호): 법인등록번호는 회사의 번호입니다."
    expect(block["기업 개황"].get_by_text(told, exact=True)).to_be_visible()
    expect(block["재무제표"]).to_contain_text("회사 값이 같은 행을 한 그룹으로")
    expect(block["재무제표"]).to_contain_text("비교에서 제외할 컬럼: 접수번호.")
    doubted = block["기업 개황"].get_by_label("법인등록번호 (jurir_no) 컬럼에")
    ask = block["기업 개황"].get_by_label("자본금 (capital) 컬럼에")
    other = block["재무제표"].get_by_label("당기 금액 (amount) 컬럼에")
    expect(ask).to_have_value("")
    expect(page.get_by_text("설명한 컬럼이 2개 있습니다")).to_be_visible()
    expect(page.get_by_text("따로 선택하세요: 기업 개황의 법인등록번호.")).to_be_visible()
    screen.picture("45-설명을 보고 정하기")
    # 답하지 않으면 저장하지 않는다.
    screen.button("표 3개 만들고 연동 시작")
    wrong = page.get_by_text("'자본금 (capital)' 컬럼의 번호 처리 방법")
    expect(wrong).to_be_visible()

    # 사람이 이미 답한 것과 번호로 보이는 값이 나온 것은 한꺼번에 답해도 바뀌지 않는다.
    other.select_option("예, 가려서 저장")
    screen.button("모두 그대로 저장으로 선택")
    expect(page.get_by_role("status")).to_contain_text("컬럼 1개를")
    expect(ask).to_have_value("keep")
    expect(wrong).to_be_hidden()
    expect(other).to_have_value("inside")
    expect(doubted).to_have_value("")
    for one in (other, doubted):
        one.select_option("아니요, 그대로 저장")
    block["기업 개황"].get_by_text("DB 이름 보기").click()
    expect(block["기업 개황"].get_by_label("행 단위")).to_have_value("회사 하나")
    expect(block["기업 개황"]).to_contain_text("회사마다 하나씩 붙는 번호")
    capital = block["기업 개황"].get_by_role("row", name="capital")
    expect(capital.get_by_label("capital 타입")).to_have_value("bigint")
    expect(capital).to_contain_text("프로그램이 표시")
    screen.picture("46-설명이 채워진 표")
    screen.button("표 3개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert {one["state"] for one in program.send(*pieces)} == {"loaded"}
    kept = as_account(
        screen.server,
        WEB,
        LOADER_ROLE,
        "SELECT concat_ws('|', t.label, t.row_meaning, c.label, c.unit, c.replacement, "
        "c.sensitivity_status) "
        "FROM catalog.table_entry t JOIN catalog.column_entry c USING (table_id) "
        "WHERE t.name = 'company' AND c.name = 'capital'",
    )
    assert kept.stdout.strip() == "기업 개황|회사 하나|자본금|원|keep|not_found"
    screen.button("표")
    page.get_by_role("row", name="기업 개황").get_by_role("button", name="열기").click()
    expect(page.get_by_role("columnheader", name="자본금 (원)")).to_be_visible()

    # 받던 데이터가 멈추었을 때에도 프로그램의 설명을 보고 답한다.
    body = {"name": "body", "replacement": "keep", "reason": "기사 번호입니다."}
    assert program.describe({"dataset": "news", "columns": [body]})[0] == 200
    late = Piece("news", ["no", "body", "constructor"], [("2", "9001011234567", "가")], ["no"])
    assert program.one(late)["reasons"] == ["numbers_found"]
    screen.button("프로그램 연동")
    expect(item).to_contain_text("프로그램의 설명 (body): 기사 번호입니다.")
    # 누르기 전에 설명이 바뀌었으면 바뀐 설명을 보인 뒤에 답을 받는다.
    body["reason"] = "기사마다 붙는 번호입니다."
    assert program.describe({"dataset": "news", "columns": [body]})[0] == 200
    screen.button("개인 번호가 아님")
    screen.button("가리지 않고 저장")
    expect(page.get_by_role("status")).to_contain_text("미리 입력한 값이 달라졌습니다")
    expect(item).to_contain_text("프로그램의 설명 (body): 기사마다 붙는 번호입니다.")
    screen.picture("47-멈춘 까닭과 설명")
    screen.button("개인 번호가 아님")
    screen.button("가리지 않고 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert program.one(late)["state"] == "loaded"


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
    screen.button("프로그램 연동")
    screen.button("자세히 보기")
    page.get_by_label("표 이름").fill("회사")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert program.one(first)["state"] == "loaded"

    # 이름을 적어 보낸 새 컬럼은 단추 하나로 더한다.
    wider = firms(("1", "가", None, "K"), also="market", source="시장")
    assert program.one(wider)["reasons"] == ["new_columns"]
    screen.button("프로그램 연동")
    expect(page.get_by_role("listitem")).to_contain_text("시장 (market)")
    screen.picture("35-새 컬럼")
    screen.button("컬럼 추가하고 받기")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert program.one(wider)["state"] == "loaded"
    screen.button("표")
    page.get_by_role("row", name="회사").get_by_role("button", name="열기").click()
    expect(page.get_by_role("columnheader", name="시장")).to_be_visible()

    # 번호의 모양이 나오면 멈추고, 목록에서 답한다. 번호는 지어낸 것이다.
    named = firms(("2", "나 900101-1234567", None))
    noted = firms(("3", "다", "9001011234567"))
    for piece, column in ((named, "name"), (noted, "memo")):
        assert program.one(piece)["columns"] == [column]
        screen.button("프로그램 연동")
        expect(page.get_by_role("listitem")).to_contain_text(
            f"보이는 값이 있어 보류했습니다: {column}."
        )
        expect(page.get_by_role("heading", name="회사 저장 중 보류됨")).to_be_visible()
        if column == "name":
            screen.picture("36-번호의 모양이 나왔을 때")
            screen.button("가려서 저장")
        else:
            # 가리지 않기로 하는 것은 한 번 더 묻는다.
            screen.button("개인 번호가 아님")
            expect(page.get_by_text("가리지 않고 그대로 저장합니다")).to_be_visible()
            screen.picture("37-가리지 않기 전에 다시 묻기")
            screen.button("취소")
            screen.button("개인 번호가 아님")
            screen.button("가리지 않고 저장")
        expect(page.get_by_role("status")).to_contain_text("설정했습니다")
        screen.title("설정할 항목이 없습니다")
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
    screen.button("프로그램 연동")
    screen.button("자세히 보기")
    screen.title("deals 저장 설정")
    expect(page.get_by_label("저장 방식")).to_have_value("replace")
    expect(page.get_by_text("area, month 값이 같은 행을 한 그룹으로 보고")).to_be_visible()
    page.get_by_text("컬럼 3개와 DB 이름 보기").click()
    expect(page.get_by_label("area 저장")).to_be_disabled()
    expect(page.get_by_label("month 타입")).to_be_disabled()
    expect(page.get_by_label("price 키")).to_be_disabled()
    page.get_by_label("표 이름").fill("거래")
    screen.picture("26-묶음마다 바꾸기")
    # 다른 방법을 고르면, 보내는 쪽과 다르다고 알린다.
    page.get_by_label("저장 방식").select_option("append")
    expect(page.get_by_text("다시 보낸 행이 중복될 수 있습니다")).to_be_visible()
    page.get_by_label("저장 방식").select_option("replace")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    row = page.get_by_role("row", name="거래")
    expect(row).to_contain_text("그룹별 교체 (area, month)")
    assert program.one(first)["state"] == "loaded"

    # 많이 지우는 조각은 멈추고, 몇 행을 지우는지 보고 넣기로 한다.
    fewer = deals(100)
    assert program.one(fewer)["reasons"] == ["too_many_deleted"]
    screen.button("프로그램 연동")
    row = page.get_by_role("row", name="삭제되는 행은 모두 200개입니다")
    row.get_by_role("button", name="자세히").click()
    screen.picture("27-많이 지우는 조각")
    screen.button("그대로 저장")
    expect(page.get_by_role("status")).to_contain_text("저장하기로 했습니다")
    assert program.one(fewer)["report"]["deleted"] == 200
    screen.button("프로그램 연동")
    cells = page.get_by_role("row", name=fewer.run_id).get_by_role("cell")
    expect(cells.nth(5)).to_have_text("200")

    # 바뀐 행만 보내게 되면, 쓸 수 있는 방법을 골라 주지 않고 묻는다.
    assert program.one(deals(1, "upsert"))["reasons"] == ["mode_changed"]
    screen.button("프로그램 연동")
    expect(page.get_by_role("listitem")).to_contain_text("이번에는 변경된 행만 들어왔습니다")
    screen.button("다시 설정")
    expect(page.get_by_label("저장 방식")).to_have_value("")
    screen.button("설정 저장")
    expect(page.get_by_text("저장 방식을 선택하세요")).to_be_visible()
    screen.button("프로그램 연동")

    # 되돌리면 지운 행이 돌아온다.
    page.get_by_role("row", name=fewer.run_id).get_by_role("button", name="되돌리기").click()
    screen.button("모두 되돌리기")
    expect(page.get_by_role("status")).to_contain_text("1건을 되돌렸습니다")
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
    screen.button("프로그램 연동")
    screen.button("확인하고 추가")
    # 처음 온 행에 번호의 모양이 있으면, 확정한 뒤에 멈추지 않게 여기에서 함께 묻는다.
    question = page.get_by_label("amount 컬럼에 주민등록번호나 카드번호가")
    expect(question).to_have_value("")
    question.select_option("컬럼별로 선택")
    expect(page.get_by_label("amount 번호 처리")).to_have_value("")
    page.get_by_label("amount 번호 처리").select_option("가리지 않음(개인 번호가 아님)")
    expect(question).to_have_value("keep")
    page.get_by_label("before 타입").select_option("numeric")
    page.get_by_label("before 번호 처리").select_option("주민등록번호 가리기")
    expect(page.get_by_label("before 타입")).to_be_disabled()
    expect(page.get_by_label("before 타입")).to_have_value("text")
    expect(page.get_by_label("before 민감도")).to_have_value("L3")
    # 가리지 않기로 되돌리면 앞에 고른 타입과 등급으로 돌아간다.
    page.get_by_label("before 번호 처리").select_option("아직 선택하지 않음")
    expect(page.get_by_label("before 타입")).to_have_value("numeric")
    expect(page.get_by_label("before 민감도")).to_have_value("L0")
    page.get_by_label("before 타입").select_option("text")
    expect(page.get_by_label("firm 번호 처리").locator("option")).to_have_count(2)
    expect(page.get_by_label("receipt 비교에서 제외")).not_to_be_checked()
    expect(page.get_by_label("firm 비교에서 제외")).to_be_hidden()
    page.get_by_label("표 이름").fill("재무제표")
    screen.picture("28-번호와 달라지는 컬럼 정하기")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert program.one(first)["state"] == "loaded"

    # 답하지 않은 컬럼에서 나오면, 멈춘 조각에서 바로 정한다.
    assert program.one(accounts("r1"))["columns"] == ["before"]
    screen.button("프로그램 연동")
    page.get_by_role("row", name="주민등록번호나 카드번호").get_by_role("button").click()
    screen.button("번호 처리 방법 선택")
    question = page.get_by_label("before 컬럼에 주민등록번호나 카드번호가")
    question.select_option("컬럼별로 선택")
    expect(page.get_by_label("before 번호 처리")).to_be_focused()
    expect(page.get_by_label("amount 번호 처리")).to_be_hidden()
    page.get_by_label("before 번호 처리").select_option("가리지 않음(개인 번호가 아님)")
    # 넣을 컬럼을 바꾸면 답이 따라가지 않는다.
    page.get_by_label("before 저장할 컬럼").select_option("저장 안 함")
    page.get_by_label("before 저장할 컬럼").select_option("before (before)")
    expect(page.get_by_label("before 번호 처리")).to_have_value("")
    page.get_by_label("before 번호 처리").select_option("가리지 않음(개인 번호가 아님)")
    screen.button("설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")

    # 접수번호만 달라진 것은 찾아 권한다. 정하면 다음부터 묻지 않는다.
    again = accounts("r2", "0")
    assert program.one(again)["reasons"] == ["too_many_deleted"]
    screen.button("프로그램 연동")
    row = page.get_by_role(
        "row", name="컬럼(receipt)을 빼고 비교하면, 실제로 사라지거나 바뀌는 행은 0개입니다"
    )
    row.get_by_role("button", name="자세히").click()
    screen.picture("29-접수번호만 달라진 조각")
    screen.button("비교에서 제외할 컬럼 선택")
    expect(page.get_by_label("receipt 비교에서 제외")).to_be_checked()
    page.get_by_text("나머지 컬럼 4개 보기").click()
    expect(page.get_by_label("name 비교에서 제외")).not_to_be_checked()
    screen.picture("30-달라지는 컬럼 정하기")
    # 넣을 표를 바꿔 보고 돌아와도, 뺀 것은 다시 골라지지 않는다.
    page.get_by_label("receipt 비교에서 제외").uncheck()
    page.get_by_label("저장할 표").select_option("새 표")
    expect(page.get_by_label("표 이름")).to_be_visible()
    page.get_by_label("저장할 표").select_option("accounts")
    expect(page.get_by_label("receipt 저장할 컬럼")).to_be_visible()
    expect(page.get_by_label("receipt 비교에서 제외")).not_to_be_checked()
    page.get_by_label("receipt 비교에서 제외").check()
    screen.button("설정 저장")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    for piece in (again, accounts("r3", "0")):
        assert program.one(piece)["report"]["deleted"] == 300
    # 정한 것은 다시 열어도 남아 있다.
    screen.button("프로그램 연동")
    page.get_by_role("row", name="재무제표 collector · accounts").get_by_role(
        "button", name="변경"
    ).click()
    expect(page.get_by_label("receipt 비교에서 제외")).to_be_checked()

    # 모두 비어서 온 컬럼은 달라지는 컬럼이라고 권하지 않는다.
    empty = accounts("r4", "0")
    empty.rows = [(*row[:3], None, row[4]) for row in empty.rows]
    assert "missing_columns" in program.one(empty)["reasons"]
    screen.button("프로그램 연동")
    page.get_by_role("row", name="모든 값이 비어 있는 컬럼이 있습니다(amount)").get_by_role(
        "button", name="자세히"
    ).click()
    expect(page.get_by_role("button", name="그대로 저장")).to_be_visible()
    expect(page.get_by_role("button", name="비교에서 제외할")).to_have_count(0)
    assert screen.problems == []


def test_the_number_of_devices_is_chosen_on_the_screen(screen: Screen) -> None:
    page, server = screen.page, screen.server
    first = start(screen)
    expect(page.get_by_text("사용할 수 있는 패스키가 하나뿐입니다")).to_be_visible()
    # 처음에는 하나로 된다. 더 많은 수는 기기를 등록한 뒤에 고를 수 있다.
    screen.button("설정")
    screen.title("설정")
    count = page.get_by_label("필요한 패스키 수")
    save = page.get_by_role("button", name="저장", exact=True)
    expect(count).to_have_value("1")
    expect(save).to_be_disabled()
    expect(page.get_by_text("엄격하게 관리하려면 2개 이상을 권장합니다")).to_be_visible()
    expect(page.get_by_text("패스키 하나로 토큰 발급, 표 숨기기와 삭제")).to_be_visible()
    expect(count.locator("option").nth(1)).to_be_disabled()
    screen.picture("31-처음 설정")
    # 하나뿐이어도 다시 들어오면 표부터 보인다.
    page.reload()
    screen.title("표")

    screen.button("패스키")
    second = second_device(screen, first)
    screen.touch(second, yes=False)
    screen.button("설정")
    count.select_option("2")
    screen.picture("32-올리기")
    save.click()
    expect(page.get_by_role("status")).to_have_text("저장했습니다.")
    expect(count).to_have_value("2")
    expect(page.get_by_text("동기화되지 않는 패스키가 2개 이상")).to_be_visible()

    # 하나를 지우면 모자란다. 무엇을 할 수 있는지 알리고, 화면에서는 낮추지 못한다.
    screen.button("패스키")
    page.get_by_role("row", name="보안 키").get_by_role("button", name="삭제").click()
    expect(page.get_by_text("패스키가 2개 이상 필요합니다")).to_be_visible()
    screen.picture("33-모자란 기기")
    page.reload()
    screen.title("패스키")
    screen.button("설정")
    expect(page.get_by_text("automaticdb change-devices 1")).to_be_visible()
    count.select_option("1")
    expect(save).to_be_disabled()
    screen.picture("34-모자란 설정")
    screen.button("차단")
    expect(page.get_by_role("status")).to_contain_text("패스키가 2개 이상 필요합니다")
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
    screen.title("사용할 언어를 선택하세요")
    screen.button("다음")
    screen.title("관리자 등록")
    page.get_by_label("설정 코드").fill(server.setup_code())
    page.get_by_label("이름", exact=True).fill("김관리")
    # 받은 글자를 HTML로 읽지 않아야 한다.
    label = page.get_by_label("패스키 이름")
    # 쓸 수 없는 이름은 기기에 묻기 전에 알린다. 기기에 쓰지 못할 패스키가 남지 않는다.
    label.fill("회사 맥북 👩\u200d💻")
    screen.button("패스키 등록")
    expect(page.get_by_role("status")).to_contain_text("사용할 수 없는 이름입니다")
    assert screen.kept(laptop) == 0
    label.fill("<img src=x onerror=alert(1)>")
    screen.picture("1-등록")
    screen.button("패스키 등록")

    screen.title("변경에 필요한 패스키 수를 정하세요")
    expect(page.get_by_text("<img src=x onerror=alert(1)> (현재 사용 중)")).to_be_visible()
    screen.button("다음")
    screen.button("다음")
    screen.button("나중에")
    screen.button("다음")
    screen.button("시작하기")
    screen.button("패스키")
    screen.title("패스키")
    expect(page.get_by_text("<img src=x onerror=alert(1)> (현재 사용 중)")).to_be_visible()
    expect(page.get_by_text("사용할 수 있는 패스키가 하나뿐입니다")).to_be_visible()
    screen.picture("2-기기 하나")

    # 지금 기기로 확인하고 나서 새 기기를 등록한다.
    page.get_by_label("새 패스키 이름").fill("보안 키")
    screen.button("패스키 추가")
    screen.title("새 패스키 등록")
    key = screen.plug("usb")
    screen.touch(laptop, yes=False)
    screen.button("새 패스키 등록하기")
    screen.title("패스키")
    expect(page.get_by_role("row", name="보안 키")).to_be_visible()
    expect(page.get_by_text("사용할 수 있는 패스키가 하나뿐입니다")).to_be_hidden()

    # 같은 기기를 또 등록하면 브라우저가 막고, 먼저 등록한 것은 그대로다.
    page.get_by_label("새 패스키 이름").fill("보안 키 또")
    screen.button("패스키 추가")
    screen.title("새 패스키 등록")
    screen.button("새 패스키 등록하기")
    expect(page.get_by_role("status")).to_contain_text("이미 등록된 패스키입니다")
    screen.button("패스키")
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
    expect(page.get_by_role("status")).to_contain_text("표를 하나 이상 선택하거나")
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
    screen.title("화면을 열지 못했습니다")
    screen.button("다시 시도")
    screen.title("표")
    screen.button("토큰")
    expect(page.get_by_role("row", name="보고서")).to_contain_text("sample_supplier")
    expect(page.get_by_text(text)).to_have_count(0)
    screen.button("중지")
    expect(page.get_by_role("row", name="보고서")).to_contain_text("중지됨")
    assert server.send("/v1/tables", headers=headers)[0] == 401

    # 기기가 답하지 않으면 바꾸지 않고, 로그인은 그대로 둔다.
    screen.button("설정")
    screen.devices.send(
        "WebAuthn.setUserVerified", {"authenticatorId": key, "isUserVerified": False}
    )
    screen.button("차단")
    expect(page.get_by_role("status")).to_contain_text("패스키 확인이 취소되었거나")
    screen.devices.send(
        "WebAuthn.setUserVerified", {"authenticatorId": key, "isUserVerified": True}
    )
    screen.button("차단")
    expect(page.get_by_text("새로 등록할 수 없습니다")).to_be_visible()
    screen.picture("5-설정")

    # 나갔다가 다른 기기로 들어온다.
    screen.button("로그아웃")
    screen.title("로그인")
    screen.picture("6-로그인")
    screen.button("패스키로 로그인")
    screen.title("표")
    screen.button("패스키")
    expect(page.get_by_text("보안 키 (현재 사용 중)")).to_be_visible()

    # 쓰던 기기를 지우면 바로 나간다.
    page.get_by_role("row", name="보안 키").get_by_role("button", name="삭제").click()
    screen.title("로그인")
    expect(page.get_by_role("status")).to_contain_text("패스키를 삭제했습니다")

    # 등록하지 않은 기기로는 들어오지 못하고, 까닭을 알려 준다.
    screen.button("패스키로 로그인")
    expect(page.get_by_role("status")).to_contain_text("로그인하지 못했습니다")
    screen.touch(key, yes=False)
    screen.touch(laptop, yes=True)

    # 손에 있는 기기로 되살린다. 거기 남은 예전 패스키가 막지 않아야 한다.
    screen.button("패스키를 모두 잃어버렸나요?")
    screen.title("계정 복구")
    page.get_by_label("설정 코드").fill(server.setup_code("--recover"))
    page.get_by_label("패스키 이름").fill("노트북")
    screen.button("패스키 등록")
    screen.title("패스키")
    expect(page.get_by_role("row", name="노트북 (현재 사용 중)")).to_be_visible()
    screen.button("로그아웃")
    screen.title("로그인")
    screen.button("패스키로 로그인")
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
    screen.button("파일 가져오기")

    # 좋은 행 열 개, 칸 수가 다른 행 1,005개, 좋은 행 열 개를 차례로 둔다.
    # 제목이 첫 줄이라 틀린 행은 12번째 줄부터 1,016번째 줄까지다.
    good = [f"{number},이름{number}" for number in range(1, 11)]
    wrong = ["틀린행"] * 1005
    rest = [f"{number},이름{number}" for number in range(11, 21)]
    text = "\n".join(["번호,이름", *good, *wrong, *rest]) + "\n"
    page.get_by_label("파일").set_input_files(csv("틀린 행.csv", text))
    screen.button("파일 불러오기")
    screen.title("새 표 만들기")

    # 검사 전 화면의 개수와 줄 번호가 맞는지 본다. 서버는 앞부분만 보낸다.
    expect(page.get_by_text("틀린 행.csv: 행 1,025개, 컬럼 2개")).to_be_visible()
    expect(
        page.get_by_text(
            "칸 수가 제목과 다른 행이 1,005개 있습니다. "
            "값이 옆 칸으로 밀렸을 수 있어 이 행은 저장하지 않습니다. "
            "줄 번호: 12, 13, 14, 15, 16, 17, 18, 19, 20, 21 외 995개"
        )
    ).to_be_visible()
    shown = page.locator("table").first.locator("tbody tr").all_inner_texts()
    assert shown == [f"{line}\t틀린행" for line in range(12, 17)]

    page.get_by_label("개인정보 포함 여부").select_option("개인정보 없음")
    screen.button("저장 전 검사")
    screen.title("검사 결과")

    # 검사한 결과의 개수가 모두 맞는지 본다.
    report = ["전체 행", "1,025", "추가", "20", "저장 제외: 칸 수가 제목과 다름", "1,005"]
    assert page.locator("dl > *").all_inner_texts() == report
    # 줄 번호는 처음 1,000개만 오고, 12번째 줄부터 1,011번째 줄까지다.
    page.get_by_text("저장하지 않는 행 1,005개의 줄 번호(처음 1,000개만 표시)").click()
    table = page.locator("table")
    assert table.locator("thead th").all_inner_texts() == ["파일의 줄", "사유", "컬럼"]
    lines = table.locator("tbody tr").all_inner_texts()
    assert lines == [f"{line}\t칸 수가 제목과 다름\t-" for line in range(12, 1012)]

    page.get_by_label("오류가 있는 행이 5%를 넘습니다").check()
    screen.button("저장")
    screen.title("1번: 틀린 행.csv")

    # 넣은 뒤에도 개수와 줄 번호가 같은지 본다.
    assert page.locator("dl > *").all_inner_texts() == report
    page.get_by_text("저장하지 않는 행 1,005개의 줄 번호(처음 1,000개만 표시)").click()
    assert page.locator("table tbody tr").all_inner_texts() == lines

    # 넣은 기록의 틀린 행 수도 맞는지 본다.
    screen.button("파일 가져오기")
    screen.title("파일 가져오기")
    cells = page.get_by_role("row", name="틀린 행.csv").locator("td").all_inner_texts()
    assert cells[0] == "1"
    assert cells[3:7] == ["20", "0", "0", "1,005"]
    assert screen.problems == []


def shown(screen: Screen) -> str:
    """화면에 보이는 글. 고르기에 든 것과 언어의 이름은 뺀다."""
    text: str = screen.page.evaluate(
        """() => {
          const copy = document.body.cloneNode(true);
          copy.querySelectorAll("script, noscript").forEach((element) => element.remove());
          copy.querySelectorAll("option").forEach((option) => option.append(" "));
          const hints = [...copy.querySelectorAll("[placeholder], [aria-label]")]
            .flatMap((element) => [element.placeholder, element.ariaLabel]);
          return [copy.textContent, ...hints].join(" ");
        }"""
    )
    return text.replace("한국어", "")


def test_scripts_do_not_take_each_others_names() -> None:
    """화면의 스크립트는 이름을 함께 쓴다. 이름이 같은 함수는 오류 없이 앞의 것을 덮는다."""
    declared = re.compile(r"^(?:async )?(?:function|const|let|class) (\w+)", re.MULTILINE)
    folder = Path(__file__).parents[1] / "src" / "automaticdb" / "web" / "screen"
    names = Counter(
        name for file in folder.glob("*.js") for name in declared.findall(file.read_text())
    )
    assert len(names) > 100
    assert [name for name, times in names.items() if times > 1] == []


def test_both_languages_have_every_word(screen: Screen) -> None:
    page = screen.page
    page.goto(f"{screen.server.origin}/")
    screen.title("사용할 언어를 선택하세요")
    # 이름과, 글인지 함수인지와, 받는 값의 수가 같아야 한다.
    flat = """(words) => {
      const found = {};
      const walk = (value, path) => {
        if (typeof value === "object") {
          for (const [name, inner] of Object.entries(value)) walk(inner, [...path, name]);
        } else found[path.join(".")] = typeof value === "function" ? value.length : typeof value;
      };
      walk(words, []);
      return found;
    }"""
    korean, english = (page.evaluate(f"({flat})({words})") for words in ("KO", "EN"))
    assert korean == english
    assert page.evaluate(f"Object.keys(({flat})(KO)).length") > 400
    # 화면의 스크립트가 부르는 이름은 모두 있어야 한다.
    folder = Path(automaticdb.__file__).parent / "web" / "screen"
    used = {
        name
        for script in folder.glob("*.js")
        for name in re.findall(r"\bT\.([\w.]+)", script.read_text())
    }
    names = {".".join(path.split(".")[:n]) for path in korean for n in range(1, 5)}
    assert {name.rstrip(".") for name in used} <= names


@pytest.mark.parametrize("browse", ["en-US"], indirect=True)
def test_the_screen_speaks_english(screen: Screen) -> None:
    page, server = screen.page, screen.server
    hangul = re.compile("[가-힣]")
    first = screen.plug("internal")
    page.goto(f"{server.origin}/")
    screen.title("Choose your language")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    assert not hangul.search(shown(screen))

    # 언어를 고르면 바로 바뀌고, 고른 것은 새로 열어도 남는다.
    page.locator(".setup").get_by_label("Language").select_option("한국어")
    screen.title("사용할 언어를 선택하세요")
    page.reload()
    screen.title("사용할 언어를 선택하세요")
    page.locator(".setup").get_by_label("언어").select_option("English")
    screen.title("Choose your language")
    screen.picture("e0-language")
    screen.button("Next")
    screen.title("Create the admin account")

    # 서버의 답도 영어이다.
    page.get_by_label("Setup code").fill("AAAA-AAAA-AAAA-AAAA")
    page.get_by_label("Name", exact=True).fill("Kim")
    screen.button("Register passkey")
    expect(page.get_by_role("status")).to_contain_text("code")
    assert not hangul.search(shown(screen))
    screen.picture("e1-register")
    page.get_by_label("Setup code").fill(server.setup_code())
    screen.button("Register passkey")
    screen.title("Choose how many passkeys changes require")
    screen.picture("e1-safety")
    assert not hangul.search(shown(screen))
    screen.button("Next")
    screen.title("Let AI suggest column names?")
    screen.picture("e1-ai")
    assert not hangul.search(shown(screen))
    screen.button("Next")
    screen.title("Connect a program that sends data")
    screen.picture("e1-connect")
    assert not hangul.search(shown(screen))
    screen.button("Later")
    screen.title("Install programs that work with AutomaticDB?")
    expect(page.get_by_role("heading", name="AutomaticREST")).to_be_visible()
    screen.picture("e1-extensions")
    assert not hangul.search(shown(screen))
    screen.button("Next")
    screen.title("You're all set")
    screen.picture("e1-done")
    assert not hangul.search(shown(screen))
    screen.button("Get started")
    screen.button("Passkeys")
    screen.title("Passkeys")
    assert not hangul.search(shown(screen))
    page.get_by_label("New passkey name").fill("Security key")
    screen.button("Add a passkey")
    screen.title("Register the new passkey")
    screen.plug("usb")
    screen.touch(first, yes=False)
    screen.button("Register new passkey")
    screen.title("Passkeys")
    screen.touch(first, yes=True)

    screen.button("Import")
    text = "no,partner,amount\nA-1,Acme,1200\nA-2,Globex,3400\nA-3,Initech\n"
    page.get_by_label("File").set_input_files(csv("orders.csv", text))
    screen.button("Open file")
    screen.title("New table")
    expect(page.get_by_text("1 row has a different number of cells")).to_be_visible()
    screen.button("Check before saving")
    expect(page.get_by_role("status")).to_contain_text("personal data")
    page.get_by_label("Personal data").select_option("No personal data")
    screen.picture("e2-import")
    assert not hangul.search(shown(screen))
    screen.button("Check before saving")
    screen.title("Check results")
    page.get_by_label("More than 5% of rows have errors").check()
    screen.picture("e3-check")
    assert not hangul.search(shown(screen))
    screen.button("Save")
    screen.title("No. 1: orders.csv")
    assert not hangul.search(shown(screen))
    screen.button("View table")
    screen.button("Table settings")
    screen.title("orders settings")
    screen.picture("e4-table")
    assert not hangul.search(shown(screen))

    screen.button("Tokens")
    page.get_by_label("Name", exact=True).fill("collector")
    page.get_by_label("Access").select_option("Write-only")
    page.get_by_label("Table names the program sends").fill("filings, prices")
    held: list[Route] = []
    page.route("**/v1/tables", held.append, times=1)
    screen.button("Issue token")
    token = page.locator("#token")
    expect(token).to_contain_text("adb_")
    program = Program(server, {"Authorization": f"Bearer {token.inner_text()}"})
    filings = Piece("filings", ["no", "name"], [("1", "Acme")], ["no"])
    prices = Piece("prices", ["area", "price"], [("a", "1")], ["area"], "replace")
    program.send(filings, prices)
    screen.button("Feeds")
    screen.title("1 item needs setup")
    # 토큰의 목록이 늦게 와도, 그사이에 연 화면을 덮지 않는다.
    with page.expect_response("**/v1/tables") as late:
        held[0].continue_()
    late.value.finished()
    page.evaluate("new Promise((done) => setTimeout(done, 100))")
    screen.title("1 item needs setup")
    screen.picture("e5-feeds")
    assert not hangul.search(shown(screen))
    page.get_by_role("listitem").get_by_role("button", name="View details").click()
    screen.title("Set up 2 new datasets")
    expect(page.locator(".tale").first).to_contain_text(
        "One row is saved per no. If the same row comes again"
    )
    screen.picture("e6-decide")
    assert not hangul.search(shown(screen))
    screen.button("Create 2 tables and connect")
    expect(page.get_by_role("status")).to_contain_text("Set up.")
    screen.title("Nothing to set up")
    assert {one["state"] for one in program.send(filings, prices)} == {"loaded"}
    screen.button("Feeds")
    screen.picture("e7-feeds")
    assert not hangul.search(shown(screen))

    screen.button("Settings")
    screen.title("Settings")
    screen.picture("e8-settings")
    assert not hangul.search(shown(screen))
    page.get_by_label("Language used in this browser").select_option("한국어")
    # 언어를 바꾸어도 로그인은 그대로이고, 보던 설정이 다시 열린다.
    screen.title("설정")
    page.reload()
    screen.title("표")
    # 로그인하기 전에도 언어를 바꿀 수 있다.
    screen.button("로그아웃")
    page.get_by_label("언어").select_option("English")
    screen.title("Log in")
    seen = [re.findall(r"status of (\d+)", problem) for problem in screen.problems]
    assert seen == [["401"]], screen.problems


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """이름을 지어 주는 척하는 AI를 함께 켠다. 내려받았을 때의 모델의 자리를 준다."""
    fitting = pick(total_memory())
    assert fitting is not None
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        Path(folder).chmod(0o755)
        monkeypatch.setenv("AUTOMATICDB_LLAMA", str(fake_llama.place(Path(folder))))
        yield Path("ai") / fitting.file


def test_the_ai_is_turned_on_and_off(model: Path, screen: Screen) -> None:
    """내려받는 일은 흉내 낸다. 진짜로는 몇 GB를 받는다."""
    page, server = screen.page, screen.server
    screen.plug("internal")
    page.goto(f"{server.origin}/")
    screen.button("다음")
    enroll(screen, server.setup_code())
    screen.button("다음")
    screen.title("AI가 컬럼 이름을 추천하게 할까요?")
    expect(page.get_by_text("모델을 내려받습니다")).to_be_visible()
    screen.picture("50-AI 켜기")

    off = page.evaluate("call('/v1/admin/ai').then((answer) => answer.data)")
    assert off["state"] == "off"
    now = {**off, "state": "loading", "done": int(off["size"] * 0.4)}
    said = {"ok": True, "data": now, "notes": [], "request_id": "x"}
    broken = {"ok": False, "error": {"code": "x", "message": "x", "what_to_do": "", "where": None}}
    asked = iter(range(100))

    def answer(route: Route) -> None:
        # 한 번 틀려도 계속 본다.
        is_broken = next(asked) == 1
        route.fulfill(status=503 if is_broken else 200, json=broken if is_broken else said)

    page.route("**/v1/admin/ai", answer)
    screen.button("내려받고 사용")
    expect(page.get_by_role("progressbar")).to_be_visible()
    screen.picture("51-AI 내려받기")
    cancel = page.get_by_role("button", name="취소", exact=True)
    cancel.focus()
    now["done"] = off["size"] // 2
    expect(page.get_by_role("progressbar")).to_have_js_property("value", now["done"])
    expect(cancel).to_be_focused()
    # 내려받는 동안 다른 일을 해도 된다.
    screen.button("다음")
    screen.button("나중에")
    screen.button("다음")
    expect(page.locator("dl")).to_contain_text("내려받는 중")
    screen.button("시작하기")
    screen.button("설정")
    expect(page.get_by_role("progressbar")).to_be_visible()
    now |= {"state": "failed", "why": "no_space"}
    expect(page.get_by_text("디스크 공간이 부족합니다")).to_be_visible()
    screen.picture("52-AI 실패")
    page.unroute("**/v1/admin/ai")

    (server.home / model).touch()
    screen.button("표")
    screen.title("표")
    screen.button("설정")
    expect(page.get_by_text("모델을 사용하고 있습니다")).to_be_visible()
    screen.picture("53-AI 설정")
    screen.button("사용 안 함")
    screen.button("취소")
    screen.button("사용 안 함")
    screen.button("삭제")
    expect(page.get_by_text("모델을 내려받습니다")).to_be_visible()
    assert not (server.home / model).exists()
    assert [re.findall(r"status of (\d+)", one) for one in screen.problems] == [["503"]]


def test_names_are_suggested_by_the_ai(model: Path, screen: Screen) -> None:
    page, server = screen.page, screen.server
    program = connect(screen, "filings", "staff")
    columns = ["corp_nm", "emp_nm", "bank_acct", "x1"]
    program.one(Piece("filings", columns, [["가", "나", "12", "1"]], ["corp_nm"]))
    # 꺼져 있으면 켤 수 있다고 알린다.
    screen.button("프로그램 연동")
    screen.title("설정이 필요한 항목이 1건 있습니다")
    screen.button("AI 추천 설정")
    screen.title("설정")

    # 짓는 동안에도 볼 수 있고, 짓고 나면 사람이 고치지 않은 칸만 채운다.
    (server.home / model).write_bytes(b"wait")
    screen.button("프로그램 연동")
    expect(page.get_by_text("AI가 이름을 추천하고 있습니다")).to_be_visible()
    screen.picture("54-AI가 짓는 중")
    screen.button("자세히 보기")
    screen.title("filings 저장 설정")
    expect(page.get_by_text("AI가 이름을 추천하고 있습니다")).to_be_visible()
    page.locator("summary").click()
    page.get_by_label("corp_nm 이름").fill("법인")
    (server.home / model).with_suffix(".gguf.go").touch()
    expect(page.get_by_label("emp_nm 이름")).to_have_value("직원 이름")
    expect(page.get_by_label("corp_nm 이름")).to_have_value("법인")
    # 번호 같은 이름은 짓지 않고 등급만 올린다.
    expect(page.get_by_label("bank_acct 이름")).to_have_value("bank_acct")
    expect(page.get_by_label("x1 이름")).to_have_value("x1")
    expect(page.get_by_label("표 이름")).to_have_value("지은 표 이름")
    expect(page.get_by_text("AI가 이름을 추천하고 있습니다")).to_be_hidden()
    expect(page.get_by_text("개인정보로 분류하는 컬럼")).to_contain_text(
        "직원 이름 (AI 추천), bank_acct (AI 추천)"
    )
    expect(page.get_by_text("표 이름과 행 단위(기록 한 건)는 AI 추천입니다.")).to_be_visible()
    screen.picture("55-AI 추천")
    screen.button("표 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    made = page.evaluate("call('/v1/tables/filings').then((answer) => answer.data)")
    assert (made["label"], made["row_meaning"]) == ("지은 표 이름", "기록 한 건")
    assert [
        (one["label"], one["sensitivity"], one["sensitivity_status"]) for one in made["columns"]
    ] == [
        ("법인", "L0", "not_found"),
        ("직원 이름", "L2", "detected"),
        ("bank_acct", "L2", "detected"),
        ("x1", "L0", "not_found"),
    ]

    # 목록에서는 지은 이름이 오면 새로 그린다.
    program.one(Piece("staff", ["emp_nm", "tel_no", "dept_cd"], [["나", "1", "A"]], ["dept_cd"]))
    screen.button("프로그램 연동")
    expect(page.get_by_text("지은 표 이름 데이터를 추가할까요?")).to_be_visible()
    expect(page.get_by_text("AI가 추천한 이름이 있습니다.")).to_be_visible()
    screen.picture("56-AI 추천 목록")
    screen.button("추가")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    assert screen.problems == []


def test_names_that_come_late_fit_in(model: Path, screen: Screen) -> None:
    """화면을 연 뒤에 온 이름이, 하던 일을 지우거나 저장을 막지 않는다."""
    page, server = screen.page, screen.server
    program = connect(screen, "staff", "visits")
    (server.home / model).write_bytes(b"wait")
    # 프로그램이 이름을 모두 알렸어도, 행 단위는 AI가 지은 것일 수 있다.
    labels = [{"name": "visit_no", "label": "방문 번호"}, {"name": "place", "label": "장소"}]
    program.describe({"dataset": "visits", "label": "방문", "columns": labels})
    program.one(Piece("visits", ["visit_no", "place"], [["v1", "가"]], ["visit_no"]))
    staff = ["emp_no", "emp_nm"]
    program.one(Piece("staff", staff, [["a1", "가"]], ["emp_no"]))
    screen.button("프로그램 연동")
    screen.button("자세히 보기")
    screen.title("새 데이터 2종 저장 설정")
    one = page.get_by_role("group", name="staff", exact=True)
    called = page.locator(".run-head .quiet").get_by_text("staff", exact=True)
    expect(called).to_be_hidden()
    one.locator("summary").click()
    hiding = one.get_by_label("emp_nm 번호 처리")
    level = one.get_by_label("emp_nm 민감도")
    hiding.select_option("other")
    expect(level).to_have_value("L3")

    (server.home / model).with_suffix(".gguf.go").touch()
    one = page.get_by_role("group", name="지은 표 이름", exact=True)
    expect(one.get_by_label("emp_nm 이름")).to_have_value("직원 이름")
    # 프로그램이 부르는 이름도 남는다.
    expect(called).to_be_visible()
    # 가리지 않기로 되돌리면 AI가 올린 등급이다.
    one.get_by_label("emp_nm 번호 처리").select_option("keep")
    expect(one.get_by_label("emp_nm 민감도")).to_have_value("L2")
    visits = page.get_by_role("group", name="방문", exact=True)
    expect(visits.get_by_text("행 단위(기록 한 건)는 AI 추천입니다.")).to_be_visible()
    screen.picture("57-늦게 온 이름")

    # 같은 모양의 데이터가 또 왔어도 본 것은 그대로다.
    program.one(Piece("staff", staff, [[f"a{n}", "나"] for n in range(30)], ["emp_no"]))
    screen.button("표 2개 만들고 연동 시작")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    made = page.evaluate("call('/v1/tables/staff').then((answer) => answer.data)")
    assert [(c["sensitivity"], c["sensitivity_status"]) for c in made["columns"]] == [
        ("L0", "not_found"),
        ("L2", "detected"),
    ]


def test_new_names_do_not_close_a_question(model: Path, screen: Screen) -> None:
    page, server = screen.page, screen.server
    program = connect(screen, "firms", "staff")
    firms = Piece("firms", ["a"], [["1"]], ["a"])
    program.one(firms)
    screen.button("프로그램 연동")
    screen.button("추가")
    expect(page.get_by_role("status")).to_contain_text("설정했습니다")
    program.one(firms)
    (server.home / model).write_bytes(b"wait")
    program.one(Piece("staff", ["emp_no", "emp_nm"], [["a1", "가"]], ["emp_no"]))
    screen.button("프로그램 연동")
    expect(page.get_by_text("AI가 이름을 추천하고 있습니다")).to_be_visible()
    screen.button("되돌리기")
    (server.home / model).with_suffix(".gguf.go").touch()
    expect(page.get_by_text("지은 표 이름 데이터를 추가할까요?")).to_be_visible()
    # 목록의 이름도 함께 바뀐다.
    expect(page.locator(".name").get_by_text("지은 표 이름", exact=True)).to_be_visible()
    screen.button("모두 되돌리기")
    expect(page.get_by_role("status")).to_contain_text("되돌렸습니다")
    assert screen.problems == []


def step(screen: Screen, name: str) -> None:
    expect(screen.page.locator(".steps [aria-current=step]")).to_have_text(name)


def test_the_first_setup_leads_the_way(screen: Screen) -> None:
    page, server = screen.page, screen.server
    laptop = screen.plug("internal")
    page.goto(f"{server.origin}/")
    screen.title("사용할 언어를 선택하세요")
    step(screen, "언어")
    screen.picture("s1-언어")
    screen.button("다음")
    step(screen, "관리자")
    screen.button("이전")
    screen.title("사용할 언어를 선택하세요")
    screen.button("다음")
    screen.title("관리자 등록")
    # 닫았다 열면 하던 단계부터 한다.
    page.reload()
    screen.title("관리자 등록")
    screen.picture("s2-관리자")

    # 서버 PC에서 낸 코드가 없으면 아무도 등록하지 못한다.
    server.setup_code()
    page.get_by_label("설정 코드").fill("AAAA-AAAA-AAAA-AAAA")
    page.get_by_label("이름", exact=True).fill("모르는 사람")
    screen.button("패스키 등록")
    expect(page.get_by_role("status")).to_contain_text("코드")
    screen.title("관리자 등록")
    assert screen.kept(laptop) == 0
    # 화면의 단계를 억지로 넘겨도 등록하지 않았으면 처음부터이다.
    page.evaluate("localStorage.setItem('automaticdb.setup', 'connect')")
    page.reload()
    screen.title("사용할 언어를 선택하세요")
    screen.button("다음")
    enroll(screen, server.setup_code())
    step(screen, "보안")
    expect(page.locator("h1")).to_be_focused()
    count = page.get_by_label("필요한 패스키 수")
    expect(count).to_have_value("1")
    expect(count.locator("option").nth(1)).to_be_disabled()
    screen.picture("s3-패스키 하나")

    # 패스키를 더 등록하면 2개로 정할 수 있다.
    page.get_by_label("새 패스키 이름").fill("보안 키")
    screen.button("패스키 추가")
    screen.title("새 패스키 등록")
    screen.picture("s3-새 패스키")
    screen.button("취소")
    screen.title("변경에 필요한 패스키 수를 정하세요")
    page.get_by_label("새 패스키 이름").fill("보안 키")
    screen.button("패스키 추가")
    screen.title("새 패스키 등록")
    screen.plug("usb")
    screen.touch(laptop, yes=False)
    screen.button("새 패스키 등록하기")
    expect(page.get_by_role("status")).to_contain_text("패스키를 등록했습니다")
    screen.touch(laptop, yes=True)
    expect(page.get_by_role("listitem").filter(has_text="보안 키")).to_be_visible()
    count.select_option("2")
    # 패스키를 추가하러 갔다 와도 골라 둔 수가 남는다.
    page.get_by_label("새 패스키 이름").fill("휴대전화")
    screen.button("패스키 추가")
    screen.button("취소")
    expect(count).to_have_value("2")
    screen.picture("s3-패스키 둘")
    screen.button("다음")
    screen.title("AI가 컬럼 이름을 추천하게 할까요?")
    step(screen, "AI 추천")
    # 실행 파일을 만들지 않은 설치에서는 어떻게 하면 되는지 알리고 넘어간다.
    expect(page.get_by_text("python tools/build_llama.py")).to_be_visible()
    screen.button("다음")
    screen.title("데이터를 보낼 프로그램을 연결하세요")
    step(screen, "프로그램 연결")

    # 앞으로 돌아가면 정한 것이 보인다. 등록은 다시 하지 않는다.
    screen.button("이전")
    screen.button("이전")
    expect(count).to_have_value("2")
    screen.button("이전")
    expect(page.get_by_text("김관리 님을 관리자로 등록했습니다.")).to_be_visible()
    expect(page.get_by_label("설정 코드")).to_have_count(0)
    screen.button("다음")
    screen.button("다음")
    screen.button("다음")
    screen.title("데이터를 보낼 프로그램을 연결하세요")

    # 나갔다 들어와도 이어서 한다.
    screen.button("로그아웃")
    screen.button("패스키로 로그인")
    screen.title("데이터를 보낼 프로그램을 연결하세요")
    page.get_by_label("프로그램 이름").fill("공시 수집")
    screen.button("발급")
    expect(page.get_by_role("status")).to_contain_text("표 이름을 하나 이상 입력하세요")
    targets = page.get_by_label("프로그램이 보낼 표 이름")
    targets.fill("filings, Filings, 공시")
    screen.button("발급")
    expect(page.get_by_role("status")).to_contain_text("사용할 수 없습니다: Filings, 공시.")
    targets.fill("filings, filings")
    page.get_by_label("유효 기간").select_option("7")
    screen.picture("s4-연결")
    # 토큰은 한 번만 오므로, 답을 기다리는 동안 다른 화면으로 가지 못한다.
    held: list[Route] = []
    answer = re.compile("/v1/admin/confirmations/")
    page.route(answer, held.append)
    with page.expect_request(answer):
        screen.button("발급")
    expect(page.locator("main")).to_have_js_property("inert", True)
    held[0].continue_()
    screen.title("토큰을 발급했습니다")
    expect(page.locator("main")).to_have_js_property("inert", False)
    text = page.locator("#token").inner_text()
    screen.picture("s4-토큰")
    days = """async () => {
      const [token] = (await call("/v1/admin/tokens")).data.tokens;
      return Math.round((new Date(token.expires_at) - new Date(token.created_at)) / 864e5);
    }"""
    assert page.evaluate(days) == 7
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    screen.button("복사")
    expect(page.get_by_role("status")).to_have_text("복사했습니다.")
    assert page.evaluate("navigator.clipboard.readText()") == text
    assert text not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    # 넣기만 하는 토큰이라 아무것도 보지 못한다.
    headers = {"Authorization": f"Bearer {text}"}
    assert server.send("/v1/tables", headers=headers)[0] == 403
    piece = Piece("filings", ["no"], [("1",)], ["no"])
    assert Program(server, headers).one(piece)["state"] == "waiting"

    # 토큰은 다시 보이지 않고, 다음 단계로 이어진다.
    page.reload()
    screen.title("함께 쓸 프로그램을 설치할까요?")
    step(screen, "확장")
    expect(page.get_by_text("아직 정식으로 배포되지 않아")).to_be_visible()
    screen.picture("s5-확장")
    screen.button("다음")
    screen.title("설정을 마쳤습니다")
    expect(page.get_by_text(text)).to_have_count(0)
    expect(page.locator("dl")).to_contain_text("토큰 1개 발급")
    expect(page.locator("dl")).to_contain_text("설치 안 함")
    screen.picture("s6-마침")
    screen.button("시작하기")
    screen.title("표")
    page.reload()
    screen.title("표")
    seen = [re.findall(r"status of (\d+)", problem) for problem in screen.problems]
    assert seen == [["401"]], screen.problems


def test_the_setup_ends_when_someone_else_registered(screen: Screen) -> None:
    page, server = screen.page, screen.server
    screen.plug("internal")
    browser = page.context.browser
    assert browser is not None
    old = browser.new_page(locale="ko-KR")
    for one in (old, page):
        one.goto(f"{server.origin}/")
        one.get_by_role("button", name="다음").click()
        expect(one.locator("h1")).to_have_text("관리자 등록")
    enroll(screen, server.setup_code())
    screen.button("다음")
    screen.button("다음")
    screen.button("나중에")
    screen.button("다음")
    # 하나뿐인 패스키를 잃으면 어떻게 되는지 마지막에 알린다.
    expect(page.get_by_text("사용할 수 있는 패스키가 하나뿐입니다")).to_be_visible()
    screen.button("시작하기")
    screen.title("표")

    # 먼저 열어 둔 다른 브라우저에서 등록하려 하면, 코드를 다시 받으라고 하지 않고 로그인하게 한다.
    old.get_by_label("설정 코드").fill("AAAA-AAAA-AAAA-AAAA")
    old.get_by_label("이름", exact=True).fill("늦은 사람")
    old.get_by_role("button", name="패스키 등록").click()
    expect(old.get_by_role("status")).to_contain_text("이미 등록된 관리자가 있습니다")
    expect(old.locator("h1")).to_have_text("로그인")

    # 등록하기 전에 멈춘 창을 나중에 열어도 설정을 잇지 않는다.
    page.evaluate("localStorage.clear(); localStorage.setItem('automaticdb.setup', 'admin')")
    page.reload()
    screen.title("로그인")
    screen.button("패스키로 로그인")
    screen.title("표")

    # 다른 탭에서 마쳤으면, 남아 있던 창도 더 잇지 않는다.
    page.evaluate("localStorage.setItem('automaticdb.setup', 'safety')")
    page.reload()
    step(screen, "보안")
    page.evaluate("localStorage.removeItem('automaticdb.setup')")
    screen.button("다음")
    screen.title("표")
    page.reload()
    screen.title("표")
    assert screen.problems == []


def test_the_setup_never_opens_for_data_already_in_use(screen: Screen) -> None:
    page = screen.page
    start(screen)
    # 다른 브라우저로 온 것과 같다.
    page.evaluate("localStorage.clear()")
    page.reload()
    screen.title("로그인")
    screen.button("패스키로 로그인")
    screen.title("표")
    # 하다 만 것이 있어도 계정을 복구하면 이어 하지 않는다.
    page.evaluate("localStorage.setItem('automaticdb.setup', 'connect')")
    screen.button("로그아웃")
    screen.button("패스키를 모두 잃어버렸나요?")
    screen.title("계정 복구")
    screen.button("취소")
    screen.title("로그인")
    screen.button("패스키를 모두 잃어버렸나요?")
    page.get_by_label("설정 코드").fill(screen.server.setup_code("--recover"))
    screen.button("패스키 등록")
    screen.title("패스키")
    page.reload()
    screen.title("표")
    assert screen.problems == []


def test_an_extension_is_installed_with_one_press(
    new_server: Callable[[], Server], browse: Callable[[Server], Screen]
) -> None:
    server = new_server()
    shelf = Shelf(server.home.parent / f"{server.home.name}-shop")
    server.program = [str(shelf.code)]
    server.start()
    assert server.command("sample").returncode == 0
    screen = browse(server)
    page = screen.page
    start(screen)
    card = page.locator("section", has=page.get_by_role("heading", name="AutomaticETL"))
    state = card.locator(".state")

    # 환경을 만들어 채우고 켜는 일은 진짜로 한다. 느린 PC에서는 기본값인 5초를 넘긴다.
    def becomes(text: str) -> None:
        expect(state).to_have_text(text, timeout=60_000)

    screen.button("확장")
    screen.title("확장")
    expect(state).to_have_text("설치 안 함")
    if DEDICATED:
        expect(page.get_by_text("전용 계정으로 실행하므로")).to_be_visible()
    else:
        expect(page.get_by_text("같은 계정으로 실행합니다")).to_be_visible()
    # 배포되지 않은 것은 까닭을 알리고, 누를 것을 두지 않는다.
    locked = page.locator("section", has=page.get_by_role("heading", name="AutomaticREST"))
    expect(locked).to_contain_text("아직 정식으로 배포되지 않아")
    expect(locked.get_by_role("button")).to_have_count(0)
    screen.picture("x1-확장")

    # 내놓은 것이 없거나 진짜가 아니면 까닭을 알리고, 다시 해 볼 수 있다.
    screen.button("설치")
    expect(card).to_contain_text("PyPI에 설치할 수 있는 버전이 없습니다")
    shelf.put("0.3.0", "forged")
    screen.button("다시 시도")
    expect(card).to_contain_text("확인하지 못해 설치하지 않았습니다")
    screen.picture("x2-진짜가 아님")

    # 한 번 누르면 찾고, 확인하고, 패스키를 묻고, 놓고, 켠다.
    shelf.put("0.4.0")
    held: list[Route] = []
    answer = re.compile("/v1/admin/confirmations/")
    page.route(answer, held.append, times=1)
    with page.expect_request(answer):
        screen.button("다시 시도")
    expect(card).to_contain_text("0.4.0 버전(2026. 12. 30. 배포)을 설치할 수 있습니다")
    expect(page.locator("#message")).to_contain_text("패스키")
    expect(state).to_have_text("설치 안 함")
    screen.picture("x3-찾음")
    held[0].continue_()
    becomes("실행 중")
    expect(card).to_contain_text("버전 0.4.0")
    screen.picture("x4-실행 중")
    # 화면이 스스로 묻는 것은 사람이 쓰는 것으로 치지 않는다.
    with page.expect_request(re.compile("/v1/admin/extensions$")) as asked:
        pass
    assert asked.value.headers["x-automaticdb-watch"] == "1"
    # 다른 주소의 화면이라 이 화면과 이어지지 않은 새 창으로 열린다.
    with page.context.expect_page() as opened:
        screen.button("열기")
    expect(opened.value).to_have_title("ETL 0.4.0")
    opened.value.close()

    # 새 버전은 찾기만 하고, 바꾸는 것은 다시 누른다.
    screen.button("새 버전 확인")
    expect(card).to_contain_text("최신 버전입니다.")
    shelf.put("0.6.0", contract=2)
    screen.button("새 버전 확인")
    expect(card).to_contain_text(
        "가장 새로운 0.6.0 버전은 지금 사용하는 AutomaticDB와 맞지 않습니다"
    )
    shelf.put("0.5.0")
    screen.button("새 버전 확인")
    expect(card).to_contain_text("0.5.0 버전")
    screen.picture("x5-새 버전")
    screen.button("나중에")
    expect(card).to_contain_text("버전 0.4.0")
    screen.button("새 버전 확인")
    screen.button("업데이트")
    expect(card).to_contain_text("버전 0.5.0", timeout=60_000)
    becomes("실행 중")
    screen.button("0.4.0 버전으로 되돌리기")
    screen.picture("x6-되돌리기")
    screen.button("되돌리기")
    expect(card).to_contain_text("버전 0.4.0", timeout=60_000)

    screen.button("중지")
    becomes("중지됨")
    screen.button("시작")
    becomes("실행 중")

    # 다른 화면에 갔다 와도 하던 일이 이어진다.
    shelf.feel("slow")
    screen.button("새 버전 확인")
    screen.button("업데이트")
    expect(card).to_contain_text("함께 필요한 파일을 받고 있습니다")
    screen.picture("x7-받는 중")
    screen.button("표")
    screen.title("표")
    screen.button("확장")
    expect(card).to_contain_text("함께 필요한 파일을 받고 있습니다")
    screen.button("취소")
    becomes("실행 중")

    screen.button("삭제")
    expect(card).to_contain_text("되돌릴 수 없습니다")
    screen.picture("x8-삭제")
    screen.button("취소")
    becomes("실행 중")
    screen.button("삭제")
    screen.button("자료까지 모두 삭제")
    becomes("설치 안 함")
    assert screen.problems == []
