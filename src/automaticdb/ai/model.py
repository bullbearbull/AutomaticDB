"""쓰는 모델과, 이 컴퓨터에 맞는 것을 고르는 규칙."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

_GIB = 1024**3
#: 운영체제가 알려 주는 메모리는 꽂은 것보다 조금 작다.
_REPORTED = 0.9


@dataclass(frozen=True)
class Model:
    #: 화면에 보이는 이름.
    name: str
    url: str
    file: str
    size: int
    sha256: str
    #: 도는 동안 쓰는 메모리. 재어 본 것이다.
    uses: int
    #: 이만큼 꽂힌 컴퓨터부터 쓴다.
    memory: int


def _gemma(kind: str, commit: str, size: int, sha256: str, uses: int, memory: int) -> Model:
    file = f"gemma-4-{kind}_q4_0-it.gguf"
    # 판을 적어 두어, 올린 곳에서 파일을 바꿔도 다른 것을 받지 않는다.
    place = f"https://huggingface.co/google/gemma-4-{kind}-it-qat-q4_0-gguf/resolve/{commit}"
    return Model(f"Gemma 4 {kind}", f"{place}/{file}", file, size, sha256, uses, memory)


#: 큰 것부터. Google이 직접 줄여 올린 파일이고 Apache 2.0이다.
MODELS = (
    _gemma(
        "E4B",
        "4b4a2c1d584be7264f87aac328a1bc739ce81b6c",
        5_154_941_280,
        "676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee",
        8_200_000_000,
        16 * _GIB,
    ),
    _gemma(
        "E2B",
        "675cff42a74c774d6cb76f76d8eacb49b48c9b93",
        3_349_516_256,
        "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634",
        4_900_000_000,
        8 * _GIB,
    ),
)


def total_memory() -> int:
    """꽂힌 메모리. 컨테이너처럼 다 쓸 수 없는 곳에서는 쓸 만큼을 GB로 적어 둔다."""
    told = os.environ.get("AUTOMATICDB_AI_MEMORY", "").strip()
    if told.isdecimal():
        return int(told) * _GIB
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def pick(memory: int, models: Sequence[Model] = MODELS) -> Model | None:
    """이 메모리에 맞는 것 가운데 가장 큰 모델. 맞는 것이 없으면 쓰지 않는다."""
    return next((one for one in models if memory >= one.memory * _REPORTED), None)
