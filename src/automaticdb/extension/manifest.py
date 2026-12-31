"""패키지 안에 적힌 설치하고 켜는 방법. 읽기만 하고, 받은 코드는 실행하지 않는다."""

from __future__ import annotations

import platform
import re
import zipfile
from pathlib import Path
from typing import Annotated, Literal

from packaging.markers import Marker
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from pydantic import BaseModel, Field, ValidationError

from automaticdb.extension.known import Extension

#: 이 AutomaticDB가 아는 명세의 버전.
_CONTRACT = 1
_LONGEST_FILE = 2 * 1024 * 1024
#: `이름==버전`과 해시들. 다른 곳에서 받거나 받은 코드로 만들게 하는 것은 적을 수 없다.
_PIN = re.compile(
    r"([a-z0-9][a-z0-9._-]*==[a-z0-9.!+_-]+)"
    r"(?: *; *([a-z0-9_.<>=! '\"()-]+?))?"
    r"((?: +--hash=sha256:[0-9a-f]{64})+)",
    re.IGNORECASE,
)

Misfit = Literal["too_old", "too_new", "python"]
Words = Annotated[list[Annotated[str, Field(max_length=200)]], Field(min_length=1, max_length=20)]


class DoesNotFit(Exception):
    """이 AutomaticDB로는 설치할 수 없는 버전."""

    def __init__(self, why: Misfit) -> None:
        super().__init__(why)
        self.why = why


class _Commands(BaseModel):
    #: 버전을 알리고 끝나는 명령과, 화면을 여는 명령에 줄 인자.
    version: Words
    screen: Words


class Manifest(BaseModel):
    contract: Literal[1]
    python: str
    requirements: str
    commands: _Commands


class _Contract(BaseModel):
    contract: int


def read(wheel: Path, extension: Extension) -> tuple[Manifest, list[str]]:
    """명세와, 딸린 라이브러리마다의 버전과 해시."""
    try:
        with zipfile.ZipFile(wheel) as package:
            text = _read_file(package, extension.manifest)
            if _Contract.model_validate_json(text).contract > _CONTRACT:
                raise DoesNotFit("too_new")
            manifest = Manifest.model_validate_json(text)
            pins = read_pins(_read_file(package, manifest.requirements).decode())
        fits = platform.python_version() in SpecifierSet(manifest.python)
    except (KeyError, ValueError, InvalidSpecifier, ValidationError, zipfile.BadZipFile) as error:
        raise DoesNotFit("too_old") from error
    if not fits:
        raise DoesNotFit("python")
    return manifest, pins


def _read_file(package: zipfile.ZipFile, name: str) -> bytes:
    if package.getinfo(name).file_size > _LONGEST_FILE:
        raise ValueError(name)
    return package.read(name)


def read_pins(text: str) -> list[str]:
    """줄마다 버전 하나와 해시가 있는 것만 받아, 읽은 것만으로 다시 적는다."""
    pins = []
    for line in text.replace("\\\n", " ").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        found = _PIN.fullmatch(line)
        if found is None:
            raise ValueError("해시와 함께 적은 버전이 아니다")
        what, marker, hashes = found.groups()
        condition = f" ; {Marker(marker)}" if marker else ""
        pins.append(f"{what}{condition} {' '.join(hashes.split())}")
    return pins
