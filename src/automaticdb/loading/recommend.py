"""처음 온 컬럼의 이름, 타입, 등급을 사람보다 먼저 채운다.

아는 것이 여럿이면 보내는 쪽이 알린 것, 같은 프로그램의 앞선 자료에서 정한 것, 값을 훑은 규칙,
이 컴퓨터의 AI가 이름을 보고 짐작한 것의 차례로 따른다. 다만 타입은 온 값이 모두 들어갈 때만
따르고, 등급은 가장 높은 것을 따른다. 조각에 적혀 오지 않은 타입은 온 값을 모두 훑었을 때만
권한다. 번호를 가리지 않는다는 답은 보호를 낮추므로 먼저 고르지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from automaticdb.loading import numbers
from automaticdb.loading.naming import is_code
from automaticdb.loading.plan import Judge
from automaticdb.loading.scan import Seen
from automaticdb.loading.values import FROM_DATABASE, ColumnType

#: 신분 번호나 계좌번호가 들어갈 수 있는 타입. 날짜와 참거짓은 이름이 비슷해도 번호가 아니다.
_HOLDS_NUMBERS = ("text", "bigint", "numeric")


@dataclass(frozen=True)
class Known:
    """같은 프로그램이 같은 이름으로 보낸 컬럼을 앞서 정한 것."""

    label: str
    description: str
    unit: str | None
    #: DB가 부르는 타입의 이름.
    type: str
    sensitivity: str
    #: 어떻게 가리는가. 가리지 않으면 비어 있다.
    hiding: str | None
    is_key: bool


def recommend(
    column: dict[str, Any],
    known: Known | None,
    described: dict[str, Any] | None = None,
    guessed: dict[str, Any] | None = None,
    *,
    is_key: bool,
) -> dict[str, Any]:
    """채워 둘 값과, 그것이 어디서 왔는가.

    `column`은 물어 둔 것에 적힌 컬럼 하나이고, `described`는 보내는 쪽이 따로 알린 설명이며,
    `guessed`는 AI의 답이다. AI는 이름을 짓고 등급을 올리기만 한다.
    """
    told = described or {}
    source: dict[str, Judge] = {}
    label = None
    if "label" in told:
        label, source["label"] = told["label"], "sender"
    elif column["source"] != column["name"]:
        label, source["label"] = column["source"], "sender"
    elif known is not None and known.label != column["name"]:
        label, source["label"] = known.label, "known"
    elif guessed and guessed["label"]:
        label, source["label"] = guessed["label"], "ai"

    kind, source["type"] = _choose_type(column, known, told, is_key=is_key)
    # 보내는 쪽이 그런 번호가 아니라고 적었어도, 다른 까닭으로 가리는 것을 풀지 않는다.
    hidings: list[tuple[str, Judge]] = []
    if known is not None and known.hiding:
        hidings.append((known.hiding, "known"))
    if told.get("replacement", "keep") != "keep":
        hidings.append((told["replacement"], "sender"))
    named = numbers.propose(told.get("label", ""))
    if not hidings:
        named = numbers.propose(column["source"]) or named
    if named and kind in _HOLDS_NUMBERS:
        hidings.append((named, "rule"))
    # 글 속에서 찾은 번호만 가리는 것보다, 값을 통째로 가리는 것이 먼저다.
    hiding, by = min(hidings, key=lambda one: one[0] == "inside", default=(None, None))
    if by is not None:
        source["replacement"] = by

    seen: Seen | None = column.get("seen")
    levels: list[tuple[str, Judge]] = []
    if column["sensitivity"]:
        levels.append((column["sensitivity"], "sender"))
    if column["pii_types"]:
        levels.append(("L2", "sender"))
    if "sensitivity" in told:
        levels.append((told["sensitivity"], "sender"))
    if known is not None:
        levels.append((known.sensitivity, "known"))
    if hiding:
        levels.append(("L3", source["replacement"]))
    if seen is not None and seen["contacts"]:
        levels.append(("L2", "rule"))
    elif seen is not None and seen["all"]:
        # 훑어보았는데 없었다는 것도 적어 둔다.
        levels.append(("L0", "rule"))
    if guessed and guessed["personal"]:
        levels.append(("L2", "ai"))
    if is_key and hiding:
        # 줄을 구분하는 컬럼은 가릴 수 없어, 등급만 올린다. 번호의 모양이 나오면 사람에게 묻는다.
        hiding = None
        del source["replacement"]
    # 높이가 같으면 앞의 것이다.
    level, source["sensitivity"] = max(levels, key=lambda one: one[0], default=(None, "person"))
    return {
        "label": label,
        "description": told.get("description") or (known.description if known else ""),
        "unit": told.get("unit") or (known.unit if known else None),
        "type": "text" if hiding else kind,
        "sensitivity": level,
        "replacement": hiding,
        "from": source,
    }


def _choose_type(
    column: dict[str, Any], known: Known | None, described: dict[str, Any], *, is_key: bool
) -> tuple[ColumnType, Judge]:
    seen: Seen | None = column.get("seen")
    before = FROM_DATABASE.get(known.type) if known else None

    if column["type"] != "text":
        told: ColumnType = column["type"]
        return (told, "sender") if seen is None or told in seen["fits"] else ("text", "rule")
    # 조각에는 모두 글자라고 적어 보내는 프로그램이 많다. 그때는 따로 알린 설명을 따른다. 설명은
    # 행을 보고 적은 것이 아니므로, 바꾸어도 다르게 적히지 않는 것을 모두 보았을 때만 따른다.
    if "type" in described:
        if is_key or seen is None or not seen["all"] or described["type"] not in seen["fits"]:
            return "text", "sender"
        is_same = described["type"] not in ("bigint", "numeric") or seen.get("same", False)
        return (described["type"], "sender") if is_same else ("text", "sender")
    if before == "text":
        return "text", "known"
    if seen is None or not seen["all"]:
        return "text", "sender"
    # 키는 타입에 따라 다른 행이 같아진다. 글자로는 다른 7.1과 7.10이 숫자로는 같다.
    if before in seen["fits"] and known is not None and (known.is_key or not is_key):
        return before, "known"
    guess = None if is_key else seen["type"]
    # 숫자처럼 생긴 번호는 글자로 둔다. 원래 이름으로 알 수 없던 것도 알린 이름으로는 알 수 있다.
    if guess in ("bigint", "numeric") and is_code(described.get("label", "")):
        guess = None
    if guess is not None:
        return guess, "rule"
    return "text", "sender"
