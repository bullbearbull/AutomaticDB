"""잘못된 요청의 위치 알림. 값은 모두 지어냈다."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from automaticdb.loading.announcement import Announcement
from automaticdb.loading.plan import read_schema_change
from automaticdb.web.admin import Proposal
from automaticdb.web.invalid import explain


def _announcement(quarantined: dict[str, Any], **source: Any) -> dict[str, Any]:
    return {
        "format_version": "1",
        "source": {
            "service": "collector",
            "dataset": "notes",
            "run_id": "run_a1",
            "piece_no": 1,
            "slice": "all",
            "collected_at": "2026-01-02T03:04:05+09:00",
            "content_sha256": "0" * 64,
            **source,
        },
        "tables": [
            {
                "target_table": "notes",
                "increment_mode": "upsert",
                "primary_key": ["no"],
                "upsert_keys": ["no"],
                "rows_read": 3,
                "row_count": 3,
                "columns": [
                    {"target_column": "no", "source_column": "번호", "type": "text"},
                    {"target_column": "memo", "source_column": "메모", "type": "text"},
                ],
                "quarantined": quarantined,
            }
        ],
    }


def test_a_broken_json_body_has_no_field_location() -> None:
    # FastAPI가 본문을 JSON으로 읽지 못했을 때 주는 오류. loc의 숫자는 글에서 몇 번째 글자인지다.
    first: dict[str, Any] = {
        "type": "json_invalid",
        "loc": ("body", 1),
        "msg": "JSON decode error",
        "input": {},
        "ctx": {"error": "Expecting property name enclosed in double quotes"},
    }
    error = explain(first, first["loc"][1:])
    assert (error.code, error.where) == ("invalid_request", None)


def test_a_key_that_was_sent_is_not_echoed_in_where() -> None:
    body = _announcement({"count": 1, "by_error": {"9001011234567": "x"}})
    with pytest.raises(ValidationError) as caught:
        Announcement.model_validate_json(json.dumps(body, ensure_ascii=False).encode())
    first = caught.value.errors()[0]
    error = explain(first, first["loc"])
    assert (error.code, error.where) == ("invalid_request", "tables[0].quarantined.by_error")
    said = {
        "message": str(error.message),
        "where": error.where,
        "what_to_do": str(error.what_to_do),
    }
    assert "9001011234567" not in json.dumps(said, ensure_ascii=False)


def test_a_choice_tag_is_not_part_of_where() -> None:
    with pytest.raises(ValidationError) as caught:
        read_schema_change.validate_python(
            {"action": "table.rename", "table": "notes", "to": "1bad"}
        )
    first = caught.value.errors()[0]
    assert explain(first, first["loc"]).where == "to"

    with pytest.raises(ValidationError) as caught:
        Proposal.model_validate({"change": {"action": "device.add", "label": ""}})
    first = caught.value.errors()[0]
    assert explain(first, first["loc"]).where == "change.label"


def test_a_field_of_the_model_is_still_in_where() -> None:
    body = _announcement({"count": 1}, content_sha256="x")
    with pytest.raises(ValidationError) as caught:
        Announcement.model_validate_json(json.dumps(body, ensure_ascii=False).encode())
    first = caught.value.errors()[0]
    assert explain(first, first["loc"]).where == "source.content_sha256"
