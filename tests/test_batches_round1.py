"""프로그램 전송 주소(batches)의 경계 테스트."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from automaticdb.web import batches


def test_gzipped_accepts_empty_content_encoding() -> None:
    """Content-Encoding 헤더가 빈 문자열이면 압축 없음으로 본다."""
    request: Any = SimpleNamespace(headers={"content-encoding": "  "})
    assert batches._gzipped(request) is False
