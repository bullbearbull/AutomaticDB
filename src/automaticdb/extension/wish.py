"""놓는 쪽과 켜는 쪽이 주고받는 파일.

둘은 다른 계정으로 돌 수 있어 서로의 폴더에 쓰지 못한다. 놓는 쪽은 켤 것을 자기 폴더에 적고, 켜는
쪽은 적힌 대로 했는지를 자기 폴더에 적는다. 비밀은 적지 않는다.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Annotated, TypeVar

from pydantic import BaseModel, Field, ValidationError

from automaticdb.extension.manifest import Words


class Program(BaseModel):
    """켤 수 있게 놓아 둔 것."""

    version: str
    #: 놓은 폴더의 이름.
    folder: Annotated[str, Field(pattern=r"^[0-9a-z][0-9a-z.+_-]*$")]
    #: 버전을 알리고 끝나는 명령과, 화면을 여는 명령에 줄 인자.
    check: Words
    screen: Words


class Wish(BaseModel):
    """놓는 쪽이 적는다. 새로 적을 때마다 번호를 올린다."""

    serial: int
    #: 없으면 끄고 켜지 않는다.
    program: Program | None
    #: 프로그램이 저장한 것도 지운다.
    forget: bool = False


class Done(BaseModel):
    """켜는 쪽이 적는다."""

    serial: int
    ok: bool


_Shape = TypeVar("_Shape", bound=BaseModel)
_LONGEST = 256 * 1024


def wish_file(folder: Path, key: str) -> Path:
    return folder / "programs" / f"{key}.json"


def done_file(folder: Path, key: str) -> Path:
    return folder / key / "done.json"


def write(file: Path, told: BaseModel, mode: int = 0o644) -> None:
    """도중에 꺼져도 반쯤 적힌 것이 남지 않게 한다."""
    fresh = file.with_suffix(".new")
    with fresh.open("w", encoding="utf-8") as place:
        os.fchmod(place.fileno(), mode)
        place.write(told.model_dump_json())
        place.flush()
        os.fsync(place.fileno())
    fresh.replace(file)


def read(file: Path, shape: type[_Shape]) -> _Shape | None:
    """없거나 알아볼 수 없으면 None.

    다른 계정이 적는 폴더에 있다. 보통 파일이 아니면 열다가 멈춰 있을 수 있어 읽지 않는다.
    """
    try:
        place = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(place).st_mode):
                return None
            return shape.model_validate_json(os.read(place, _LONGEST))
        finally:
            os.close(place)
    except (OSError, ValidationError):
        return None
