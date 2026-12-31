"""함께 넣은 화면. 외부에서 아무것도 받지 않는다."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import Response

_FOLDER = Path(__file__).parent

_HEADERS = {
    # 이 프로그램이 준 스크립트, 모양, 글꼴만 쓰고, 다른 화면 안에 들어가지 않는다.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # 판을 올린 뒤에 예전 화면이 남지 않게 늘 새로 묻는다.
    "Cache-Control": "no-cache",
}

router = APIRouter(include_in_schema=False)


def _file(name: str, kind: str) -> Response:
    return Response((_FOLDER / name).read_bytes(), media_type=kind, headers=_HEADERS)


@router.get("/")
def page() -> Response:
    return _file("index.html", "text/html; charset=utf-8")


@router.get("/screen/{name}.js")
def script(
    name: Literal[
        "ai",
        "app",
        "decide",
        "extensions",
        "feed",
        "language",
        "load",
        "setup",
        "table",
        "words-en",
        "words-ko",
    ],
) -> Response:
    return _file(f"{name}.js", "text/javascript; charset=utf-8")


@router.get("/screen/style.css")
def style() -> Response:
    return _file("style.css", "text/css; charset=utf-8")


@router.get("/screen/fonts/{name}.woff2")
def font(
    name: Literal[
        "hahmlet-korean-wght-normal",
        "hahmlet-latin-wght-normal",
        "IBMPlexSansKR-Medium",
        "IBMPlexSansKR-Regular",
    ],
) -> Response:
    answer = _file(f"fonts/{name}.woff2", "font/woff2")
    # 모두 1.5MB이고 달라지지 않으므로, 화면을 열 때마다 다시 받지 않게 한다.
    answer.headers["Cache-Control"] = "max-age=86400"
    return answer
