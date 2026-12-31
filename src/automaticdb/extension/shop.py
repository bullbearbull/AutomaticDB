"""PyPI에서 버전의 목록과 파일을 받는다.

정해 둔 두 곳에만 묻고, 다른 곳으로 돌리면 따르지 않는다.
"""

from __future__ import annotations

import hashlib
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from email.message import Message
from http.client import HTTPException
from pathlib import Path
from typing import IO, Annotated
from urllib.parse import urlsplit

from packaging.utils import InvalidWheelFilename, parse_wheel_filename
from packaging.version import Version
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

_INDEX = "https://pypi.org"
_FILES = "https://files.pythonhosted.org/"
_LIST_TYPE = "application/vnd.pypi.simple.v1+json"
_PROOF_TYPE = "application/vnd.pypi.integrity.v1+json"
_TIMEOUT_S = 30
_CHUNK = 256 * 1024
#: 목록, 증명, 패키지의 크기는 이보다 훨씬 작다. 끝없이 받지 않게 한다.
_LONGEST_LIST = 20 * 1024 * 1024
_LONGEST_PROOF = 1024 * 1024
_LONGEST_WHEEL = 100 * 1024 * 1024


class NotReached(Exception):
    """닿지 못했거나, 알아볼 수 없는 답이 왔다."""


class NotThere(Exception):
    """그런 것이 없다."""


class Stopped(Exception):
    """사람이 그만두었다."""


@dataclass(frozen=True)
class Release:
    """설치할 수 있는 파일 하나."""

    version: Version
    file: str
    url: str
    sha256: str
    released_at: str
    #: 만든 쪽이 거둬들였다.
    withdrawn: bool


class _Hashes(BaseModel):
    sha256: Annotated[str, Field(pattern="^[0-9a-f]{64}$")] | None = None


class _File(BaseModel):
    filename: str
    url: str
    hashes: _Hashes
    upload_time: Annotated[AwareDatetime | None, Field(alias="upload-time")] = None
    #: 거둬들였으면 참이거나 그 까닭.
    yanked: bool | str = False


class _List(BaseModel):
    files: list[_File]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def list_releases(package: str, stop: threading.Event) -> list[Release]:
    """어느 PC에나 설치할 수 있는 파일(wheel)이 있는 버전들."""
    try:
        text = _read(f"{_INDEX}/simple/{package}/", _LIST_TYPE, _LONGEST_LIST, stop)
    except NotThere:
        return []
    try:
        found = _List.model_validate_json(text)
    except ValidationError as error:
        raise NotReached(f"{_INDEX}의 목록을 읽을 수 없습니다") from error
    return [release for file in found.files if (release := _release(package, file)) is not None]


def _release(package: str, file: _File) -> Release | None:
    try:
        name, version, _, tags = parse_wheel_filename(file.filename)
    except InvalidWheelFilename:
        return None
    is_for_all = any(str(tag) == "py3-none-any" for tag in tags)
    if name != package or not is_for_all or file.hashes.sha256 is None:
        return None
    if not file.url.startswith(_FILES) or file.upload_time is None:
        return None
    return Release(
        version=version,
        file=file.filename,
        url=file.url,
        sha256=file.hashes.sha256,
        released_at=file.upload_time.isoformat(),
        withdrawn=file.yanked is not False,
    )


def read_proof(package: str, release: Release, stop: threading.Event) -> bytes:
    """그 파일의 출처 증명. 없으면 NotThere."""
    address = f"{_INDEX}/integrity/{package}/{release.version}/{release.file}/provenance"
    return _read(address, _PROOF_TYPE, _LONGEST_PROOF, stop)


def fetch(release: Release, folder: Path, stop: threading.Event) -> Path:
    content = _read(release.url, "*/*", _LONGEST_WHEEL, stop)
    if hashlib.sha256(content).hexdigest() != release.sha256:
        raise NotReached(f"{release.file}의 해시가 목록과 다릅니다")
    place = folder / release.file
    place.write_bytes(content)
    return place


def _read(address: str, kind: str, limit: int, stop: threading.Event) -> bytes:
    request = urllib.request.Request(address, headers={"Accept": kind, "User-Agent": "automaticdb"})
    host = urlsplit(address).hostname
    parts: list[bytes] = []
    size = 0
    try:
        with _opener.open(request, timeout=_TIMEOUT_S) as answer:
            while chunk := answer.read1(_CHUNK):
                if stop.is_set():
                    raise Stopped
                size += len(chunk)
                if size > limit:
                    raise NotReached(f"{host}에서 받는 것이 너무 큽니다")
                parts.append(chunk)
    except urllib.error.HTTPError as error:
        error.close()
        raise (NotThere if error.code == 404 else NotReached)(f"{host}: {error}") from error
    except (OSError, HTTPException) as error:
        raise NotReached(f"{host}: {error}") from error
    return b"".join(parts)
