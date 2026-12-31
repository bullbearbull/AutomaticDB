"""확인을 마친 파일로 프로그램의 파이썬 환경을 만든다.

`pip`은 AutomaticDB에 버전을 고정해 넣은 것을 쓰고, 이 PC에 있는 `pip` 설정은 읽지 않는다. 이미
만들어진 파일(wheel)만 풀어 놓으므로 받은 코드는 실행되지 않는다. 한 번 채운 환경의 파이썬은 받은
코드를 불러올 수 있으므로, 이쪽에서는 다시 켜지 않는다.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from automaticdb.extension.family import end_descendants
from automaticdb.extension.shop import Stopped
from automaticdb.postgres import child_environment
from automaticdb.process import say

_LIMIT_S = 1800.0
#: 회사 프록시나 인증서를 거쳐야 할 때 쓴다.
_OUTSIDE = (
    "HTTPS_PROXY",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)
_PIP = [sys.executable, "-I", "-m", "pip", "--isolated", "--no-input", "--no-color"]
_QUIET = ["--disable-pip-version-check", "--no-cache-dir", "--quiet"]
#: 목록에 적힌 해시와 같은, 이미 만들어진 파일만 쓴다.
_ONLY_LISTED = ["--require-hashes", "--only-binary", ":all:", "--no-deps"]
_INDEX = ["--index-url", "https://pypi.org/simple/"]


class NotPlaced(Exception):
    """환경을 만들지 못했다. 까닭은 기록에 남긴다."""


def this_python() -> str:
    """환경을 만드는 파이썬. 이것이 바뀌거나 없어지면 만들어 둔 환경도 다시 만들어야 한다."""
    return os.path.realpath(sys.executable)


def make(place: Path, stop: threading.Event) -> None:
    """빈 환경. `pip`도 넣지 않는다."""
    _run([sys.executable, "-I", "-m", "venv", "--without-pip", str(place)], place.parent, stop)


def fetch(place: Path, listed: Path, kept: Path, stop: threading.Event) -> None:
    """목록에 적힌 것을 `kept`에 받는다."""
    words = ["--dest", str(kept), "--requirement", str(listed)]
    _run([*_pip(place), "download", *_QUIET, *_ONLY_LISTED, *_INDEX, *words], kept, stop)


def fill(place: Path, listed: Path, kept: Path, stop: threading.Event) -> None:
    """받아 둔 것만으로 채운다. 인터넷에 접속하지 않는다."""
    words = ["--no-index", "--find-links", str(kept), "--requirement", str(listed)]
    _run([*_pip(place), "install", *_QUIET, *_ONLY_LISTED, *words], kept, stop)


def _pip(place: Path) -> list[str]:
    return [*_PIP, "--python", str(place / "bin" / "python")]


def temporary_folder() -> Path:
    """도구들이 받던 것을 잠깐 두는 곳. 도중에 멈추면 남으므로 이쪽 폴더에 둔다."""
    return Path(os.environ["HOME"]) / "tmp"


def _run(command: list[str], folder: Path, stop: threading.Event) -> None:
    temporary_folder().mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=temporary_folder(), ignore_cleanup_errors=True
    ) as temporary:
        _run_with(command, folder, temporary, stop)


def _run_with(command: list[str], folder: Path, temporary: str, stop: threading.Event) -> None:
    outside = {name: os.environ[name] for name in _OUTSIDE if name in os.environ}
    settings = {"HOME": os.environ["HOME"], "PIP_CONFIG_FILE": os.devnull, "TMPDIR": temporary}
    process = subprocess.Popen(
        command,
        cwd=folder,
        env=child_environment(**outside, **settings),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        # 놓은 것은 프로그램의 계정이 읽어야 한다. 쓰는 것은 이쪽만 한다.
        umask=0o022,
    )
    try:
        deadline = time.monotonic() + _LIMIT_S
        while True:
            try:
                _, trouble = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if stop.is_set():
                    raise Stopped from None
                if time.monotonic() > deadline:
                    raise NotPlaced from None
    finally:
        if process.poll() is None:
            # `pip`은 자신을 한 번 더 켠다. 더 켜지 못하게 세우고 함께 끝낸다.
            process.send_signal(signal.SIGSTOP)
            end_descendants(process.pid)
            process.kill()
            process.wait()
    if process.returncode != 0:
        say(f"확장을 설치하지 못했습니다: {trouble.decode(errors='replace').strip()[-2000:]}")
        raise NotPlaced
