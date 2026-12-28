"""처음 온 컬럼을 훑어, 사람보다 먼저 무엇을 채우는가."""

from __future__ import annotations

import random
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from automaticdb.loading.recommend import Known, recommend
from automaticdb.loading.scan import ColumnScan, Seen, merge


def look(values: Iterable[str], title: str = "값") -> Seen:
    scan = ColumnScan()
    for value in values:
        scan.see(value)
    return scan.result(title)


def people(some: random.Random, count: int) -> list[str]:
    """지어낸 주민등록번호."""
    days = [date(1930, 1, 1) + timedelta(days=some.randrange(25000)) for _ in range(count)]
    return [f"{day:%y%m%d}{some.choice('12')}{some.randrange(10**6):06}" for day in days]


def amounts(some: random.Random, count: int) -> list[str]:
    return [str(int(10 ** some.uniform(3, 15))) for _ in range(count)]


@pytest.mark.parametrize(
    ("values", "title", "expected"),
    [
        (map(str, range(30)), "수량", "bigint"),
        ((f"{n}.5" for n in range(30)), "비율", "numeric"),
        ((f"2026-01-{n:02}" for n in range(1, 31)), "낸 날", "date"),
        # 날짜와 참거짓은 값이 모두 같아도 알 수 있다.
        (["2026-01-01"] * 20, "기준일", "date"),
        (["true"] * 20, "상장", "boolean"),
        # 넉넉히 보지 못했다.
        (map(str, range(19)), "수량", None),
        (["7"] * 100, "수량", None),
        # 숫자처럼 생긴 번호와, 붙여 쓴 날짜.
        (map(str, range(30)), "corp_code 고유번호", None),
        (map(str, range(10000, 10030)), "우편", None),
        # 바꾸면 다르게 적히는 것.
        ((f"{n}." for n in range(30)), "비율", None),
        (["-0", *map(str, range(30))], "수량", None),
        (["2026-01-01T23:30:00-05:00"] * 20, "낸 때", None),
        (["2026-01-01T23:30:00"] * 20, "낸 때", "timestamp"),
        ((f"202601{n:02}" for n in range(1, 31)), "낸 날", None),
        ((f"0{n}" for n in range(30)), "수량", None),
        ([*map(str, range(30)), "-"], "수량", None),
    ],
)
def test_a_type_is_recommended_only_when_enough_was_seen(
    values: Iterable[str], title: str, expected: str | None
) -> None:
    assert look(values, title)["type"] == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a@example.com", True),
        ("전화 02-000-0000", True),
        ("01000000000", True),
        ("0505-000-0000", True),
        # 앞을 0으로 채운 번호.
        ("0012345678", False),
        ("https://example.com/article/0012345678", False),
        ("2026-01-01", False),
    ],
)
def test_one_contact_is_enough(value: str, expected: bool) -> None:
    assert look([*["글"] * 30, value])["contacts"] == expected


def test_a_column_with_a_persons_number_is_never_called_harmless() -> None:
    some = random.Random(1)
    for count in (20, 200, 1000):
        for _ in range(20):
            assert look(people(some, count))["number"] == "found"
            # 사업자번호와 생년월일을 섞어 적은 칸은 자릿수가 고르지 않아도 금액이 아니다.
            mixed = [value[: some.choice((6, 7, 8, 10, 13))] for value in people(some, count)]
            seen = look([*mixed, *people(some, 1)])
            assert (seen["number"], seen["type"]) == ("found", None)
    seen = look(amounts(some, 5000))
    assert (seen["number"], seen["type"]) == ("amount", "bigint")


def test_pieces_seen_apart_agree_on_the_wider_answer() -> None:
    whole, part = look(map(str, range(30))), look(f"{n}.5" for n in range(30))
    assert merge(None, whole, is_first=True) == whole
    # 훑지 못한 조각이 하나라도 있으면 모두 본 것이 아니다.
    assert merge(None, whole) == merge(whole, None) == {**whole, "all": False}
    assert (merge(merge(None, whole), whole) or whole)["all"] is False
    assert merge(whole, part) == {**part, "type": "numeric"}
    words = look(["없음"] * 30)
    assert merge(merge(whole, part), words) == {**words, "fits": [], "type": None}
    few = look(["1"])
    assert (merge(whole, few) or few)["type"] == "bigint"
    found, amount = look(people(random.Random(2), 30)), look(amounts(random.Random(2), 5000))
    assert (merge(found, amount) or amount)["number"] == "found"


KNOWN = Known("고유번호", "회사마다 하나", None, "bigint", "L1", None, is_key=False)


def fill(
    known: Known | None = None,
    described: dict[str, Any] | None = None,
    *,
    is_key: bool = False,
    **told: Any,
) -> dict[str, Any]:
    column = {"name": "corp", "source": "corp", "type": "text", "sensitivity": None}
    return recommend({**column, "pii_types": [], **told}, known, described, is_key=is_key)


def test_the_sender_is_followed_first_and_then_earlier_answers() -> None:
    assert (fill()["label"], fill()["type"], fill()["sensitivity"]) == (None, "text", None)
    seen = look(map(str, range(30)))
    earlier = fill(KNOWN, seen=seen)
    assert (earlier["label"], earlier["type"], earlier["sensitivity"]) == (
        "고유번호",
        "bigint",
        "L1",
    )
    assert earlier["from"] == {"label": "known", "type": "known", "sensitivity": "known"}
    told = fill(KNOWN, source="회사", type="numeric", sensitivity="L2", seen=seen)
    assert (told["label"], told["type"], told["sensitivity"]) == ("회사", "numeric", "L2")
    assert told["from"] == {"label": "sender", "type": "sender", "sensitivity": "sender"}


def test_a_type_that_loses_values_is_not_followed() -> None:
    words = look(["가", "나"])
    assert fill(KNOWN, seen=words)["type"] == "text"
    left = fill(type="bigint", seen=words)
    assert (left["type"], left["from"]["type"]) == ("text", "rule")
    # 온 것을 모두 보지 못했으면 보내는 쪽이 적은 타입만 따른다.
    part = merge(None, look(map(str, range(30))))
    for seen in (None, part):
        assert (fill(KNOWN, seen=seen)["type"], fill(type="bigint", seen=seen)["type"]) == (
            "text",
            "bigint",
        )
    # 숫자로는 같은 7.1과 7.10이 한 행이 되지 않게, 키였던 것만 키의 타입으로 권한다.
    versions = look(["7.1", "7.10"])
    number = replace(KNOWN, type="numeric")
    assert fill(number, seen=versions)["type"] == "numeric"
    assert fill(number, is_key=True, seen=versions)["type"] == "text"
    assert fill(replace(number, is_key=True), is_key=True, seen=versions)["type"] == "numeric"


def test_only_more_protection_is_chosen_beforehand() -> None:
    # 보내는 쪽이 낮게 적어도, 앞서 정한 것과 훑어본 것 가운데 높은 것을 따른다.
    contacts = look(["02-000-0000", "a@example.com", ""])
    assert fill(sensitivity="L0", seen=contacts)["sensitivity"] == "L2"
    assert fill(KNOWN, sensitivity="L0")["sensitivity"] == "L1"
    assert fill(pii_types=["이름"])["sensitivity"] == "L2"
    assert fill(sensitivity="L0", pii_types=["이름"])["sensitivity"] == "L2"
    assert fill(seen=look(["가"]))["from"]["sensitivity"] == "rule"

    hidden = fill(source="대표자 주민등록번호")
    assert (hidden["replacement"], hidden["sensitivity"]) == ("resident", "L3")
    # 숫자만 든 계좌번호는 숫자처럼 보이고, 보내는 쪽이 숫자라고 적기도 한다.
    account = look(str(10**size + n) for size in (10, 11, 13) for n in range(20))
    assert account["type"] == "bigint"
    for told in ("text", "bigint"):
        one = fill(source="입금계좌", type=told, seen=account)
        assert (one["replacement"], one["type"], one["sensitivity"]) == ("account", "text", "L3")
    assert fill(source="여권 만료일", type="date")["replacement"] is None
    key = fill(source="계좌번호", is_key=True)
    assert (key["replacement"], key["sensitivity"]) == (None, "L3")
    sealed = Known("비고", "", None, "text", "L3", "inside", is_key=False)
    assert fill(sealed, seen=look(["가"]))["from"]["replacement"] == "known"
    # 키는 가릴 수 없고, 번호의 모양이 나온 컬럼은 까닭이 있어도 사람이 답한다.
    assert fill(sealed, is_key=True)["replacement"] is None
    amount = look(amounts(random.Random(3), 5000))
    assert fill(source="금액", seen=amount)["replacement"] is None


def test_a_description_is_followed_but_never_lowers_protection() -> None:
    told = {"label": "법인등록번호", "type": "numeric", "sensitivity": "L0", "unit": "원"}
    numbers = look([f"{n}.5" for n in range(30)])
    plain = fill(KNOWN, told, source="corp_no", seen=numbers)
    assert (plain["label"], plain["type"], plain["unit"]) == ("법인등록번호", "numeric", "원")
    # 앞서 정한 등급이 더 높으면 그것을 따르고, 값이 들어가지 않는 타입은 따르지 않는다.
    assert (plain["sensitivity"], plain["from"]["sensitivity"]) == ("L1", "known")
    assert fill(None, told, seen=look(["가"]))["type"] == "text"
    # 키이거나, 온 값을 모두 보지 못했거나, 숫자로 바꾸면 다르게 적히면 알린 타입을 따르지 않는다.
    assert fill(None, told, seen=numbers, is_key=True)["type"] == "text"
    assert fill(None, told)["type"] == "text"
    unsure: list[Any] = [
        {**numbers, "all": False},
        {key: value for key, value in numbers.items() if key != "same"},
        look(["7.", "8"]),
        merge(look(["7.", "8"]), numbers),
    ]
    assert {fill(None, told, seen=one)["type"] for one in unsure} == {"text"}
    # 조각에 적은 타입이 있으면 그것이 먼저다. 이름으로 번호인 것을 알면 숫자로 권하지 않는다.
    assert fill(None, told, type="bigint")["type"] == "bigint"
    counted = look(map(str, range(30)))
    assert fill(None, {"label": "수량"}, seen=counted)["type"] == "bigint"
    assert fill(None, {"label": "상품 코드"}, seen=counted)["type"] == "text"

    keep = {"replacement": "keep", "reason": "회사의 번호입니다."}
    sealed = Known("비고", "", None, "text", "L3", "inside", is_key=False)
    assert fill(sealed, keep)["replacement"] == "inside"
    # 글 속의 번호만 가리던 컬럼이라도, 값이 통째로 번호라고 알리면 통째로 가린다.
    for whole in ({"replacement": "passport"}, {"label": "여권번호"}):
        assert fill(sealed, whole)["replacement"] == "passport"
    assert fill(sealed, source="여권번호")["replacement"] == "inside"
    assert fill(None, keep, source="주민등록번호")["replacement"] == "resident"
    assert fill(None, keep, seen=look(["9001011234567"]))["replacement"] is None
    masked = fill(None, {"replacement": "card", "type": "bigint"})
    assert (masked["replacement"], masked["type"], masked["sensitivity"]) == ("card", "text", "L3")
    assert fill(None, {"label": "여권번호"})["replacement"] == "passport"
    assert fill(None, {"replacement": "card"}, is_key=True)["replacement"] is None
