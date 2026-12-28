"""처음 온 컬럼을 훑어, 사람보다 먼저 무엇을 채우는가."""

from __future__ import annotations

import random
from collections.abc import Iterable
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
        ((f"202601{n:02}" for n in range(1, 31)), "낸 날", None),
        ((f"0{n}" for n in range(30)), "수량", None),
        ([*map(str, range(30)), "-"], "수량", None),
    ],
)
def test_a_type_is_recommended_only_when_enough_was_seen(
    values: Iterable[str], title: str, expected: str | None
) -> None:
    assert look(values, title)["type"] == expected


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
    assert merge(None, whole) == merge(whole, None) == whole
    assert merge(whole, part) == {**part, "type": "numeric"}
    words = look(["없음"] * 30)
    assert merge(merge(whole, part), words) == {**words, "fits": [], "type": None}
    few = look(["1"])
    assert (merge(whole, few) or few)["type"] == "bigint"
    found, amount = look(people(random.Random(2), 30)), look(amounts(random.Random(2), 5000))
    assert (merge(found, amount) or amount)["number"] == "found"


KNOWN = Known("고유번호", "회사마다 하나", None, "bigint", "L1", None)


def fill(known: Known | None = None, *, is_key: bool = False, **told: Any) -> dict[str, Any]:
    column = {"name": "corp", "source": "corp", "type": "text", "sensitivity": None}
    return recommend({**column, "pii_types": [], **told}, known, is_key=is_key)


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


def test_only_more_protection_is_chosen_beforehand() -> None:
    # 보내는 쪽이 낮게 적어도, 앞서 정한 것과 훑어본 것 가운데 높은 것을 따른다.
    contacts = look(["02-000-0000", "a@example.com", ""])
    assert fill(sensitivity="L0", seen=contacts)["sensitivity"] == "L2"
    assert fill(KNOWN, sensitivity="L0")["sensitivity"] == "L1"
    assert fill(pii_types=["이름"])["sensitivity"] == "L2"
    assert fill(seen=look(["가"]))["from"]["sensitivity"] == "rule"

    hidden = fill(source="대표자 주민등록번호")
    assert (hidden["replacement"], hidden["sensitivity"]) == ("resident", "L3")
    sealed = Known("비고", "", None, "text", "L3", "inside")
    assert fill(sealed, seen=look(["가"]))["from"]["replacement"] == "known"
    # 키는 가릴 수 없고, 번호의 모양이 나온 컬럼은 까닭이 있어도 사람이 답한다.
    assert fill(sealed, is_key=True)["replacement"] is None
    amount = look(amounts(random.Random(3), 5000))
    assert fill(source="금액", seen=amount)["replacement"] is None
