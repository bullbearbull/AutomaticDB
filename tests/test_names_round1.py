"""로컬 AI가 지은 이름과 모델 고르기. 모델 없이 답 글만으로 시험한다."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

from automaticdb.ai import names
from automaticdb.ai.model import MODELS, pick, total_memory

_GIB = 1024**3


def _asked(*columns: str, **labels: str) -> dict[str, Any]:
    return {
        "program": "hr",
        "dataset": "emp_master",
        "keys": ["emp_no"],
        "columns": [{"name": name, "type": "text", "label": labels.get(name)} for name in columns],
    }


def _said(**columns: tuple[str, bool]) -> str:
    return json.dumps(
        {
            "table": "직원",
            "row": "직원 한 명",
            "columns": {n: {"label": one, "personal": p} for n, (one, p) in columns.items()},
        },
        ensure_ascii=False,
    )


def test_extra_text_around_the_answer_is_ignored() -> None:
    said = _said(a=("사번", False), b=("이름", True))
    for answer in (f"다음과 같습니다.\n{said}\n이상입니다.", f"```json\n{said}\n```"):
        kept = names.read(answer, _asked("a", "b"))
        assert kept["label"] == "직원"
        assert kept["columns"]["b"] == {"label": "이름", "personal": True}


@pytest.mark.parametrize(
    "answer",
    [
        # 이름이 비어 있으면 죽지 않고, 답을 받지 못한 것으로 본다.
        '{"table": "직원", "row": "직원 한 명", "columns":'
        ' {"a": {"label": null, "personal": false}, "b": {"label": "이름", "personal": true}}}',
        '{"table": "직원", "row": "직원 한 명", "columns":'
        ' {"a": "사번", "b": {"label": "이름", "personal": true}}}',
        # 개인정보인지를 글로 적으면 거짓으로 읽지 않는다.
        '{"table": "직원", "row": "직원 한 명", "columns":'
        ' {"a": {"label": "사번", "personal": "true"}, "b": {"label": "이름", "personal": true}}}',
        # 이름이 없는 컬럼을 받아 두면 다시 묻지 않게 된다.
        '{"table": "직원", "row": "직원 한 명", "columns":'
        ' {"a": {"personal": false}, "b": {"label": "이름", "personal": true}}}',
        # 같은 컬럼을 두 번 적으면 뒤엣것이 개인정보 등급을 낮추지 못하게 한다.
        '{"table": "직원", "row": "직원 한 명", "columns":'
        ' {"a": {"label": "사번", "personal": true},'
        '  "a": {"label": "사번", "personal": false},'
        '  "b": {"label": "이름", "personal": true}}}',
    ],
)
def test_a_malformed_answer_is_rejected(answer: str) -> None:
    with pytest.raises(ValueError):
        names.read(answer, _asked("a", "b"))


def test_names_that_differ_only_in_spacing_are_duplicates() -> None:
    kept = names.read(_said(a=("직원 이름", False), b=("직원이름", False)), _asked("a", "b"))
    assert [one["label"] for one in kept["columns"].values()] == [None, None]
    # 이미 있는 이름과 띄어쓰기만 달라도 마찬가지다.
    said = json.dumps(
        {
            "table": "직원",
            "row": "직원 한 명",
            "columns": {"a": {"label": "직원이름", "personal": False}, "b": {"personal": False}},
        },
        ensure_ascii=False,
    )
    kept = names.read(said, _asked("a", "b", b="직원 이름"))
    assert kept["columns"]["a"]["label"] is None


def test_memory_written_with_spaces_is_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    # 컨테이너 밖 컴퓨터의 메모리를 보고 큰 모델을 고르면 안 된다.
    monkeypatch.setattr(
        os, "sysconf", lambda name: 64 * _GIB // 4096 if name == "SC_PHYS_PAGES" else 4096
    )
    monkeypatch.setenv("AUTOMATICDB_AI_MEMORY", " 8 ")
    assert total_memory() == 8 * _GIB
    assert pick(total_memory()) is MODELS[1]
