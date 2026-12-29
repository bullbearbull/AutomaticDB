"""앞선 판이 만든 데이터 폴더를 이어 쓰는가."""

from __future__ import annotations

import shutil
from collections.abc import Callable

import pytest

from automaticdb import dbsetup
from automaticdb.layout import find_layout
from automaticdb.postgres import find_binaries
from tests.conftest import DEDICATED, Server


@pytest.mark.skipif(DEDICATED, reason="예전 폴더를 시험하는 계정으로 만들어서, 전용 계정이 못 쓴다")
def test_a_folder_from_the_first_version_is_brought_up_to_date(
    new_server: Callable[[], Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    server = new_server()
    layout = find_layout(server.home)
    layout.private.mkdir(parents=True, mode=0o700)
    every = dbsetup.find_migrations()
    first = {"0001_start.sql": every["0001_start.sql"]}
    with monkeypatch.context() as old:
        old.setattr(dbsetup, "find_migrations", lambda: first)
        dbsetup.prepare(layout, find_binaries())
    server.start()
    server.register()
    assert server.command("sample").returncode == 0
    assert len(server.rows(table="sample_supplier")) == 3


@pytest.mark.skipif(DEDICATED, reason="예전 폴더를 시험하는 계정으로 만들어서, 전용 계정이 못 쓴다")
def test_a_copy_left_by_an_update_wins_over_the_data(
    new_server: Callable[[], Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    """프로그램까지 바꾸고 복사본을 지우기 전에 꺼졌다. 새 버전이 되돌린 뒤 다시 고친다."""
    server = new_server()
    layout = find_layout(server.home)
    layout.private.mkdir(parents=True, mode=0o700)
    every = dbsetup.find_migrations()
    first = {"0001_start.sql": every["0001_start.sql"]}
    with monkeypatch.context() as old:
        old.setattr(dbsetup, "find_migrations", lambda: first)
        dbsetup.prepare(layout, find_binaries())
    shutil.copytree(layout.data, layout.kept)
    dbsetup.prepare(layout, find_binaries(), trial=True)
    assert layout.kept.exists()
    # 반쯤 지우다 만 것과 반쯤 복사하다 만 것도 치운다.
    layout.dropped.mkdir()
    layout.unfinished_copy.mkdir()
    shutil.rmtree(layout.data / "base")
    server.start()
    server.register()
    assert server.command("sample").returncode == 0
    assert [path.name for path in layout.private.glob("data*")] == ["data"]
