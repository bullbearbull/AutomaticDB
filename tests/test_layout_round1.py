"""폴더 자리의 경계 경우."""

from __future__ import annotations

import pwd
import sys
from pathlib import Path
from typing import Any

import pytest

from automaticdb import layout
from automaticdb.errors import SetupError


def test_relative_xdg_data_home_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", "상대 경로/자료")
    monkeypatch.setattr(sys, "platform", "linux")
    assert layout.default_home(dedicated=False) == (
        Path.home() / ".local" / "share" / "automaticdb"
    )


def test_unknown_uid_is_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(uid: int) -> Any:
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", missing)
    with pytest.raises(SetupError):
        layout.current_account()
