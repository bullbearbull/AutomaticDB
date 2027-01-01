"""모델 파일을 내려받아 두고, 지운다.

받던 파일이 남아 있으면 쓰기로 한 것이다. 도중에 꺼졌으면 다시 켤 때 이어서 받는다.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import threading
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import Literal

from automaticdb.ai.model import Model

State = Literal["off", "loading", "ready", "failed"]
Failure = Literal["no_space", "network", "wrong_file"]

_CHUNK = 1024 * 1024
_TIMEOUT_S = 60
#: 끊기면 이만큼씩 쉬었다가 이어 받는다. 조금이라도 더 받았으면 처음부터 다시 센다.
_WAITS_S = (2.0, 10.0, 30.0, 60.0, 120.0)
#: 다 받은 뒤에도 디스크에 이만큼은 남긴다.
_SPARE = 2 * 1024**3


class Store:
    def __init__(self, folder: Path, model: Model, *, spare: int = _SPARE) -> None:
        self.model = model
        self.path = folder / model.file
        self._part = folder / f"{model.file}.part"
        self._spare = spare
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.failure: Failure | None = None

    @property
    def state(self) -> State:
        if self.path.exists():
            return "ready"
        if self.failure is not None:
            return "failed"
        return "loading" if self._part.exists() else "off"

    @property
    def done(self) -> int:
        """지금까지 받은 바이트."""
        if self.path.exists():
            return self.model.size
        return self._part.stat().st_size if self._part.exists() else 0

    def resume(self) -> None:
        """받다가 꺼졌으면 이어서 받는다."""
        if self._part.exists():
            self.use()

    def use(self) -> None:
        with self._lock:
            if self.path.exists():
                return
            if self._thread is not None and self._thread.is_alive():
                if self.failure is None:
                    return
                # 실패를 알린 앞 받기가 아직 끝나는 중이다. 기다려야 다시 누른 것이 버려지지 않는다.
                self._thread.join()
            self.failure = None
            self._stop.clear()
            self._part.touch(mode=0o600)
            self._thread = threading.Thread(target=self._fetch, daemon=True)
            self._thread.start()

    def drop(self) -> None:
        """받던 것도 멈추고, 받아 둔 것을 지운다."""
        with self._lock:
            self._stop.set()
            if self._thread is not None:
                self._thread.join()
            self._thread = None
            self.failure = None
            # 앞선 판이 쓰던 모델도 함께 지운다.
            for file in self.path.parent.glob("*.gguf*"):
                file.unlink(missing_ok=True)

    def _fetch(self) -> None:
        try:
            self.failure = self._fetch_all()
        except OSError:
            # 디스크에 쓰지 못했다.
            self.failure = "no_space"

    def _fetch_all(self) -> Failure | None:
        waits = iter(_WAITS_S)
        first = True
        while (before := self.done) < self.model.size:
            if shutil.disk_usage(self._part.parent).free < self.model.size - before + self._spare:
                return "no_space"
            fetched = self._fetch_on(before, restart=first)
            first = False
            if self._stop.is_set():
                return None
            if fetched == "restart":
                continue
            if fetched == "wrong":
                self.failure = "wrong_file"
                self._part.unlink(missing_ok=True)
                return self.failure
            if self.done > before:
                waits = iter(_WAITS_S)
            elif self._stop.wait(wait := next(waits, 0.0)) or not wait:
                return None if self._stop.is_set() else "network"
        with self._part.open("rb") as file:
            found = hashlib.file_digest(file, "sha256").hexdigest()
        if self._stop.is_set():
            return None
        if self.done != self.model.size or found != self.model.sha256:
            # 이어 받아서는 고칠 수 없다. 지우는 사이에 꺼 둔 것으로 보이지 않게 먼저 적는다.
            self.failure = "wrong_file"
            self._part.unlink()
            return self.failure
        self._part.rename(self.path)
        return None

    def _fetch_on(self, start: int, *, restart: bool) -> Literal["restart", "wrong"] | None:
        """받은 데까지의 뒤를 잇는다. 끊기면 받은 만큼 남기고 돌아온다.

        처음부터 다시 받아야 하면 "restart", 다른 파일이면 "wrong"을 돌려준다.
        """
        request = urllib.request.Request(self.model.url, headers={"Range": f"bytes={start}-"})
        try:
            answer = urllib.request.urlopen(request, timeout=_TIMEOUT_S)
        except urllib.error.HTTPError as error:
            error.close()
            # 받던 파일보다 짧아졌으면 이어 받을 자리가 없다. 처음부터 받는다.
            if restart and start and error.code == 416:
                with self._part.open("wb"):
                    pass
                return "restart"
            return None
        except (OSError, HTTPException):
            return None
        with answer, self._part.open("r+b") as file:
            # 이어 주지 않는 곳이면 처음부터 온다.
            at = start if answer.status == 206 else 0
            if answer.status == 206:
                told = re.match(r"bytes (\d+)-\d+/(\d+)", answer.headers.get("Content-Range", ""))
                if told is not None:
                    if int(told.group(2)) != self.model.size:
                        # 전체 크기가 다르면 이어 받아도 맞는 파일이 되지 않는다.
                        return "wrong"
                    if int(told.group(1)) > start:
                        # 건너뛴 만큼은 채울 수 없어 버린다.
                        return None
                    at = int(told.group(1))
            file.truncate(at)
            file.seek(0, 2)
            while not self._stop.is_set() and file.tell() <= self.model.size:
                try:
                    # 모이기를 기다리지 않고 온 만큼 받는다. 느린 곳에서도 바로 멈출 수 있다.
                    chunk = answer.read1(_CHUNK)
                except (OSError, HTTPException):
                    return None
                if not chunk:
                    return None
                file.write(chunk)
        return None
