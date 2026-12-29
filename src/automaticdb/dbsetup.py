"""데이터 폴더를 만들고 이 프로그램의 표를 최신 모양으로 맞춘다.

DB 계정으로 도는 별도의 프로세스다. 최고 관리자는 이 일을 하는 동안에만 로그인할 수 있고, 그때의
서버는 DB 계정만 들어가는 폴더의 소켓으로만 열린다. 할 일이 없으면 서버를 켜지 않고 끝난다.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path

import psycopg
from psycopg import sql

from automaticdb.errors import SetupError
from automaticdb.layout import DATABASE, Layout
from automaticdb.postgres import (
    ADMIN_ROLE,
    MAJOR,
    child_environment,
    is_ready,
    server_command,
    wait_until_off,
    write_access_rules,
)
from automaticdb.process import say, sync_folder

_START_LIMIT_S = 60.0


def find_migrations() -> dict[str, str]:
    """마이그레이션의 이름과 내용. 이름순으로 적용한다."""
    here = Path(__file__).parent
    packaged = here / "_migrations"
    folder = packaged if packaged.is_dir() else here.parents[1] / "migrations"
    found = _read_migrations(folder)
    if not found:
        raise SetupError(f"마이그레이션을 찾지 못했습니다: {folder}")
    return found


def _read_migrations(folder: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.sql"))}


def is_applied(layout: Layout, folder: Path) -> bool:
    """그 폴더의 마이그레이션이 이 데이터에 이미 모두 적용되어 있는가."""
    return _read_record(layout) == _digests(_read_migrations(folder))


@contextlib.contextmanager
def alone(layout: Layout) -> Iterator[None]:
    """데이터 폴더를 만들고 옮기는 일은 한 번에 하나만 한다.

    켠 쪽이 갑자기 죽으면 이 일을 하던 프로세스만 남아 있을 수 있다. 끝나기를 기다린다.
    """
    # 관리자가 만들어도 DB 계정이 열 수 있다. 폴더에는 그 둘만 들어간다.
    options = os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW
    place = os.open(layout.private / "setup.lock", options, 0o644)
    try:
        fcntl.flock(place, fcntl.LOCK_EX)
        yield
    finally:
        os.close(place)


def prepare(layout: Layout, binaries: Path, *, trial: bool = False) -> None:
    """`trial`은 업데이트가 새 버전을 시험하는 때다. 떼어 둔 복사본을 그대로 둔다."""
    write_access_rules(layout)
    if not trial:
        _put_back(layout)
    if not (layout.data / "PG_VERSION").exists():
        _create_data_folder(layout, binaries)
    version = (layout.data / "PG_VERSION").read_text(encoding="utf-8").strip()
    if version != str(MAJOR):
        raise SetupError(
            f"데이터 폴더는 PostgreSQL {version}의 것인데 프로그램은 {MAJOR}을 씁니다."
        )
    migrations = find_migrations()
    wanted = _digests(migrations)
    if _read_record(layout) == wanted:
        return
    layout.setup_record.unlink(missing_ok=True)
    _apply_as_admin(layout, binaries, migrations)
    layout.setup_record.write_text(json.dumps(wanted, indent=2) + "\n", encoding="utf-8")


def _put_back(layout: Layout) -> None:
    """새 버전을 시험하다 그만두었으면, 떼어 둔 복사본으로 되돌린다.

    시험하는 동안에는 밖에서 데이터를 받지 않으므로 되돌려도 잃는 것이 없다. 도중에 꺼져도 복사본이
    제자리로 가기 전까지는 다음에 켤 때 처음부터 다시 한다.
    """
    for leftover in (layout.unfinished_copy, layout.dropped):
        if leftover.exists():
            shutil.rmtree(leftover)
    if not layout.kept.exists():
        return
    # 도는 채로 폴더만 옮기면, 옮긴 뒤에도 거기에 계속 적는다.
    wait_until_off(layout.data)
    # 새 버전이 적은 기록이 남으면, 되돌린 데이터에도 마이그레이션이 적용된 것으로 안다.
    layout.setup_record.unlink(missing_ok=True)
    if layout.data.exists():
        layout.data.rename(layout.dropped)
    layout.kept.rename(layout.data)
    sync_folder(layout.private)
    say("업데이트하기 전의 데이터로 되돌렸습니다.")
    if layout.dropped.exists():
        shutil.rmtree(layout.dropped)


def _digests(migrations: dict[str, str]) -> dict[str, str]:
    return {name: _digest(text) for name, text in migrations.items()}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_record(layout: Layout) -> dict[str, str] | None:
    """마지막으로 끝까지 마친 설정의 기록. 없거나 읽을 수 없으면 처음부터 다시 확인한다."""
    try:
        record = json.loads(layout.setup_record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _create_data_folder(layout: Layout, binaries: Path) -> None:
    if layout.data.exists() and any(layout.data.iterdir()):
        raise SetupError(f"PostgreSQL의 데이터가 아닌 것이 들어 있습니다: {layout.data}")
    # 도중에 꺼져도 반쯤 만든 폴더가 남지 않게, 다른 이름으로 만들고 나서 옮긴다.
    unfinished = layout.private / "data.new"
    if unfinished.exists():
        shutil.rmtree(unfinished)
    _run(
        [
            str(binaries / "initdb"),
            f"--pgdata={unfinished}",
            f"--username={ADMIN_ROLE}",
            # 이 프로그램이 규칙을 넘기지 않고 켜면 아무도 들어오지 못한다.
            "--auth=reject",
            "--encoding=UTF8",
            # 운영체제의 정렬 규칙을 쓰지 않는다. 운영체제가 바뀌어도 순서와 색인이 그대로다.
            "--locale=C",
            "--locale-provider=builtin",
            "--builtin-locale=C.UTF-8",
        ],
        "데이터 폴더를 만들지 못했습니다.",
    )
    if layout.data.exists():
        layout.data.rmdir()
    unfinished.rename(layout.data)


def _run(command: list[str], failure: str, *, text_in: str | None = None) -> None:
    answer = subprocess.run(
        command,
        input=text_in,
        stdin=subprocess.DEVNULL if text_in is None else None,
        capture_output=True,
        text=True,
        env=child_environment(),
        check=False,
    )
    if answer.returncode != 0:
        raise SetupError(f"{failure}\n{answer.stderr.strip()[-2000:]}")


def _set_admin_login(layout: Layout, binaries: Path, *, allowed: bool) -> None:
    """서버를 켜지 않고 단독 모드로 최고 관리자의 로그인을 열거나 막는다."""
    _run(
        [
            str(binaries / "postgres"),
            "--single",
            "-D",
            str(layout.data),
            "-c",
            "exit_on_error=on",
            "postgres",
        ],
        "최고 관리자의 로그인을 바꾸지 못했습니다.",
        text_in=f"ALTER ROLE {ADMIN_ROLE} {'LOGIN' if allowed else 'NOLOGIN'};\n",
    )


def _apply_as_admin(layout: Layout, binaries: Path, migrations: dict[str, str]) -> None:
    layout.admin_socket.mkdir(mode=0o700, exist_ok=True)
    _set_admin_login(layout, binaries, allowed=True)
    server = subprocess.Popen(
        server_command(binaries, layout, admin=True),
        env=child_environment(),
        stdin=subprocess.DEVNULL,
    )
    try:
        _wait_until_ready(server, layout)
        _create_database(layout)
        with _connect(layout, DATABASE) as conn:
            _migrate(conn, migrations)
    except psycopg.Error as error:
        raise SetupError(f"이 프로그램의 표를 맞추지 못했습니다.\n{error}") from error
    finally:
        server.send_signal(signal.SIGINT)
        server.wait()
        _set_admin_login(layout, binaries, allowed=False)


def _wait_until_ready(server: subprocess.Popen[bytes], layout: Layout) -> None:
    deadline = time.monotonic() + _START_LIMIT_S
    while not is_ready(layout, server):
        if server.poll() is not None:
            raise SetupError(f"PostgreSQL이 켜지다가 멈췄습니다. 기록: {layout.log}")
        if time.monotonic() > deadline:
            raise SetupError("PostgreSQL이 제때 켜지지 않았습니다.")
        time.sleep(0.1)


def _connect(layout: Layout, database: str) -> psycopg.Connection:
    return psycopg.connect(
        host=str(layout.admin_socket),
        port=5432,
        dbname=database,
        user=ADMIN_ROLE,
        autocommit=True,
    )


def _create_database(layout: Layout) -> None:
    with _connect(layout, "postgres") as conn:
        found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [DATABASE]).fetchone()
        if found is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
        for name in (DATABASE, "postgres", "template1"):
            conn.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name))
            )


def _migrate(conn: psycopg.Connection, migrations: dict[str, str]) -> None:
    conn.execute("CREATE SCHEMA IF NOT EXISTS catalog")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog.schema_migration (
            name       text PRIMARY KEY,
            sha256     text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    rows = conn.execute("SELECT name, sha256 FROM catalog.schema_migration").fetchall()
    applied: dict[str, str] = dict(rows)
    unknown = sorted(set(applied) - set(migrations))
    if unknown:
        raise SetupError(
            "더 새로운 버전의 프로그램이 쓰던 데이터입니다. 모르는 마이그레이션: "
            + ", ".join(unknown)
        )
    for name, text in migrations.items():
        if name in applied:
            if applied[name] != _digest(text):
                raise SetupError(f"이미 적용한 마이그레이션의 내용이 바뀌었습니다: {name}")
            continue
        with conn.transaction():
            conn.execute(text.encode("utf-8"))
            conn.execute(
                "INSERT INTO catalog.schema_migration (name, sha256) VALUES (%s, %s)",
                [name, _digest(text)],
            )


def command(layout: Layout, binaries: Path, *, trial: bool = False) -> list[str]:
    """이 일을 할 프로세스의 명령."""
    parts = {key: str(value) for key, value in asdict(layout).items()}
    words = [json.dumps(parts), str(binaries), *(["trial"] if trial else [])]
    return [sys.executable, "-m", "automaticdb.dbsetup", *words]


def main() -> int:
    parts = json.loads(sys.argv[1])
    layout = Layout(**{**parts, "home": Path(parts["home"])})
    try:
        with alone(layout):
            prepare(layout, Path(sys.argv[2]), trial=sys.argv[3:] == ["trial"])
    except SetupError as error:
        print(error, file=sys.stderr)
        return 1
    except OSError as error:
        print(f"폴더를 쓸 수 없습니다: {error.filename} ({error.strerror})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
