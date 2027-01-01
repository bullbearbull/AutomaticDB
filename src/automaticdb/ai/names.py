"""모델에게 묻는 말과, 받은 답을 거르는 규칙."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from pydantic import TypeAdapter, ValidationError

from automaticdb.access.change import Label
from automaticdb.loading import numbers

#: 한 번에 묻는 컬럼의 수. 많으면 답이 길어져 오래 걸린다.
MOST_ASKED = 30
#: 한 번에 묻는 이름의 글자를 모두 더한 수. 답에도 그대로 적으므로, 길면 제때 끝나지 않는다.
MOST_LETTERS = 600
#: 모델에게 보이는 이름의 길이. 보내는 쪽이 적은 이름은 길거나 여러 줄일 수 있다.
_LONGEST_SHOWN = 60
#: 이보다 긴 이름은 표의 제목으로 쓰기 어렵다.
_LONGEST = 30

_RULE = """\
데이터베이스 표에 붙일 한국어 이름을 짓습니다. 프로그램이 보낸 데이터의 컬럼 이름을 보고, \
사무실에서 쓰는 짧은 한국어 이름을 답하세요.
- table: 표의 이름. 2~12자.
- row: 한 행이 무엇인지. "주문 한 건"처럼 짧은 명사구.
- columns: 컬럼마다 label은 한국어 이름(2~12자), personal은 그 값으로 특정한 개인을 알아볼 수 \
있으면 true.
- 줄임말은 풀어서 옮기고, 뜻을 모르면 받은 이름을 그대로 적으세요. 단위나 설명은 덧붙이지 마세요."""

_LABEL: TypeAdapter[str] = TypeAdapter(Label)


def question(asked: dict[str, Any]) -> dict[str, Any]:
    """`llama-server`에 보낼 것. 없는 컬럼을 지어내거나 빠뜨리지 못하게 답의 모양을 정해 준다."""
    text = "\n".join(
        [
            f"프로그램: {_shown(asked['program'])}",
            f"데이터: {_shown(asked['dataset'])}",
            f"키: {', '.join(asked['keys']) or '없음'}",
            "컬럼:",
            *(
                f"- {one['name']} ({one['type']})"
                + (f": {_shown(one['label'])}" if one["label"] else "")
                for one in asked["columns"]
            ),
        ]
    )
    short = {"type": "string", "minLength": 1, "maxLength": _LONGEST}
    personal = {"type": "boolean"}
    columns = {
        # 이미 이름이 있는 컬럼은 개인정보인지만 묻는다.
        one["name"]: _object(
            {"personal": personal} if one["label"] else {"label": short, "personal": personal}
        )
        for one in asked["columns"]
    }
    shape = _object({"table": short, "row": short, "columns": _object(columns)})
    return {
        "messages": [{"role": "system", "content": _RULE}, {"role": "user", "content": text}],
        "temperature": 0,
        "max_tokens": 200 + 80 * len(columns),
        "cache_prompt": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "names", "schema": shape, "strict": True},
        },
    }


def _shown(text: str) -> str:
    return " ".join(text.split())[:_LONGEST_SHOWN]


def _object(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }


def read(answer: str, asked: dict[str, Any]) -> dict[str, Any]:
    """답에서 쓸 수 있는 것만 남긴다. 쓰지 못할 이름은 비워 두어, 받은 이름을 쓰게 한다.

    모양이 어긋난 답은 받지 않는다. 받아 두면 다시 묻지 않게 되기 때문이다.
    """
    told = _told(answer)
    labels: dict[str, str | None] = {}
    personal = []
    for one in asked["columns"]:
        said = told["columns"][one["name"]]
        if not isinstance(said, dict) or not isinstance(said.get("personal"), bool):
            raise ValueError("답의 모양이 맞지 않다")
        label = said.get("label", "")
        if not isinstance(label, str) or (not one["label"] and "label" not in said):
            raise ValueError("답의 모양이 맞지 않다")
        labels[one["name"]] = _usable(label, one["name"])
        # 주민등록번호 같은 이름은 틀릴 때가 있어 쓰지 않고, 등급만 올린다.
        if said["personal"] or numbers.propose(label):
            personal.append(one["name"])
    # 이름이 같은 컬럼이 둘이면 어느 것인지 알 수 없다. 띄어쓰기만 달라도 같은 이름이다.
    count = Counter(
        _same(one) for one in [*labels.values(), *(c["label"] for c in asked["columns"])]
    )
    return {
        "label": _usable(told["table"], asked["dataset"]),
        "row_meaning": _usable(told["row"], asked["dataset"]) or "",
        "columns": {
            name: {
                "label": label if count[_same(label)] == 1 else None,
                "personal": name in personal,
            }
            for name, label in labels.items()
        },
    }


def _told(answer: str) -> dict[str, Any]:
    """답 앞뒤에 붙은 글은 버린다. 같은 칸을 두 번 적은 답은 받지 않는다."""
    start = answer.find("{")
    if start < 0:
        raise ValueError("답에서 표의 이름을 찾지 못했다")
    told, _ = json.JSONDecoder(object_pairs_hook=_once).raw_decode(answer[start:])
    if not isinstance(told, dict) or not isinstance(told.get("columns"), dict):
        raise ValueError("답의 모양이 맞지 않다")
    if "table" not in told or "row" not in told:
        raise ValueError("답의 모양이 맞지 않다")
    return told


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    told: dict[str, Any] = {}
    for key, value in pairs:
        if key in told:
            raise ValueError("답에 같은 칸이 두 번 있다")
        told[key] = value
    return told


def _same(label: str | None) -> str | None:
    return "".join(label.split()).casefold() if label else None


def _usable(text: str, name: str) -> str | None:
    try:
        label = _LABEL.validate_python(text)
    except ValidationError:
        return None
    is_plain = label.casefold() != name.casefold() and len(label) <= _LONGEST
    is_plain = is_plain and not numbers.propose(label)
    return label if is_plain else None
