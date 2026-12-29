"""새 버전을 받아 바꾸고, 안 되면 이전 버전으로 돌아가는가.

GitHub에 있는 것 대신 임시 저장소를 두고, 거기에서 받은 폴더에 설치해서 켠다.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from automaticdb.layout import find_layout
from automaticdb.postgres import find_binaries
from tests.conftest import DEDICATED, KEEPER, Server, as_account, pids_of, wait_for

ROOT = Path(__file__).parents[1]
UV = os.environ.get("UV") or shutil.which("uv")

pytestmark = pytest.mark.skipif(UV is None, reason="uv가 없다")

_FILES = ("pyproject.toml", "uv.lock", "README.md", "LICENSE", ".gitignore")
_FOLDERS = ("src", "migrations", "tools")
#: 새 버전에서 더하는 마이그레이션.
_ADDED = "9999_new.sql"
#: 웹이 켜질 때 처음 하는 일. 바꾸면 켜지지 않는 버전이 된다.
_WEB = "src/automaticdb/web/__main__.py"
_FIRST = "    stop_when_abandoned()\n"


def _run(*command: str | Path, cwd: Path) -> str:
    away = ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    return subprocess.run(
        [str(word) for word in command],
        cwd=cwd,
        env={name: value for name, value in os.environ.items() if name not in away},
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _git(folder: Path, *words: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    return _run("git", *who, *words, cwd=folder).strip()


class Program:
    """임시 저장소와, 거기에서 받아 설치한 폴더."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.origin = base / "origin"
        self.folder = base / "program"
        self.origin.mkdir()
        for name in _FOLDERS:
            unused = shutil.ignore_patterns("__pycache__", "_postgres", "_llama")
            shutil.copytree(ROOT / name, self.origin / name, ignore=unused)
        for name in _FILES:
            shutil.copy(ROOT / name, self.origin / name)
        # 올려 둔 것과 같은 방식의 저장소로 시험한다.
        _git(self.origin, "init", "--quiet", "--initial-branch=main", "--object-format=sha256")
        self.release("첫 버전")
        _git(base, "clone", "--quiet", str(self.origin), str(self.folder))
        environment = self.folder / ".venv"
        python = Path(sys.executable).resolve()
        _run(UV or "", "venv", "--quiet", "--python", python, environment, cwd=self.folder)
        _run(UV or "", "sync", "--quiet", "--frozen", "--no-dev", cwd=self.folder)
        self.python = str(environment / "bin" / "python")
        self.servers: list[Server] = []

    def release(self, title: str) -> str:
        """`origin`의 폴더에 있는 것을 새 버전으로 낸다."""
        _git(self.origin, "add", "--all")
        _git(self.origin, "commit", "--quiet", "--message", title)
        return _git(self.origin, "rev-parse", "HEAD")

    def rewrite(self, name: str, before: str, after: str) -> None:
        path = self.origin / name
        text = path.read_text()
        assert before in text
        path.write_text(text.replace(before, after, 1))

    def add_migration(self, text: str) -> None:
        (self.origin / "migrations" / _ADDED).write_text(text)

    def name_version(self, version: str) -> None:
        path = self.origin / "src" / "automaticdb" / "__init__.py"
        path.write_text(f'"""시험."""\n\n__version__ = "{version}"\n')

    @property
    def head(self) -> str:
        return _git(self.folder, "rev-parse", "HEAD")

    @property
    def leftovers(self) -> list[str]:
        """바꾼 파일과, 업데이트가 풀어 둔 것."""
        return [
            *_git(self.folder, "status", "--porcelain").splitlines(),
            *(path.name for path in (self.folder / ".git").glob("automaticdb-update*")),
        ]

    def server(self) -> Server:
        server = Server(self.base / f"data{len(self.servers)}", self.python)
        self.servers.append(server)
        return server


@pytest.fixture
def program(monkeypatch: pytest.MonkeyPatch) -> Iterator[Program]:
    # 받은 폴더에는 PostgreSQL이 없다. 시험하는 쪽의 것을 함께 쓴다.
    monkeypatch.setenv("AUTOMATICDB_PG_BIN", str(find_binaries()))
    base = Path(tempfile.mkdtemp(prefix="adbu", dir="/tmp"))
    base.chmod(0o755)
    one = Program(base)
    yield one
    for server in one.servers:
        if server.process is not None and server.process.poll() is None:
            server.stop()
    shutil.rmtree(base)


@pytest.fixture
def server(program: Program) -> Server:
    """예시 데이터를 넣고 로그인해 둔 것."""
    one = program.server()
    one.start()
    one.register()
    assert one.command("sample").returncode == 0
    return one


def _version(server: Server) -> str:
    version: str = server.ask("/v1/health")["version"]
    return version


def _count(server: Server) -> int:
    return len(server.rows(table="sample_purchase_order"))


def _in_db(server: Server, text: str) -> str:
    """집행의 계정으로 물은 답. 되지 않으면 오류의 글."""
    answer = as_account(server, KEEPER, "access_writer", text)
    return answer.stdout.strip() if answer.returncode == 0 else answer.stderr


def _copies(server: Server) -> list[str]:
    return sorted(path.name for path in (server.home / "postgres").glob("data.*"))


def test_a_new_version_replaces_the_running_one(program: Program, server: Server) -> None:
    assert server.process is not None
    old_web = pids_of(server, "automaticdb.web")
    program.name_version("2.0")
    program.add_migration(
        "CREATE TABLE access.fresh AS SELECT 7 AS value; GRANT SELECT ON access.fresh TO PUBLIC;"
    )
    new = program.release("표를 하나 더한다")

    answer = server.command("update")
    assert answer.returncode == 0, answer.stderr
    assert "- 표를 하나 더한다" in answer.stdout
    assert f"http://localhost:{server.port} 에서 다시 실행 중입니다" in answer.stdout
    # 켠 프로세스가 그대로이므로, 터미널이나 launchd는 꺼진 줄 모른다.
    assert server.process.poll() is None
    assert set(old_web).isdisjoint(pids_of(server, "automaticdb.web"))
    assert (program.head, _version(server)) == (new, "2.0")
    assert _in_db(server, "SELECT value FROM access.fresh") == "7"
    # 로그인도 데이터도 그대로다.
    assert _count(server) == 40
    assert (_copies(server), program.leftovers) == ([], [])

    again = server.command("update")
    assert (again.returncode, again.stdout) == (0, "이미 최신 버전입니다.\n")
    server.stop()
    server.start()
    assert _count(server) == 40


def test_a_version_that_does_not_start_is_undone(program: Program, server: Server) -> None:
    old, version = program.head, _version(server)
    # 표를 비운 뒤에 웹이 켜지지 않는다.
    program.name_version("2.0")
    program.add_migration("DELETE FROM access.session; DROP TABLE load.guess;")
    program.rewrite(_WEB, _FIRST, "    boom()\n")
    program.release("켜지지 않는 버전")

    answer = server.command("update")
    assert answer.returncode == 1
    assert "NameError" in answer.stderr
    assert "새 버전이 이 PC에서 실행되지 않았습니다" in answer.stderr
    assert "업데이트하기 전과 같습니다" in answer.stdout
    assert "이전 버전으로 다시 실행 중입니다" in answer.stdout
    assert (program.head, _version(server)) == (old, version)
    # 지운 로그인이 돌아와 있다.
    assert _count(server) == 40
    assert _in_db(server, "SELECT to_regclass('load.guess')") == "load.guess"
    assert (_copies(server), program.leftovers) == ([], [])

    # 고친 버전이 나오면 받는다.
    program.rewrite(_WEB, "    boom()\n", _FIRST)
    program.add_migration("DROP TABLE load.guess; CREATE TABLE load.guess ();")
    program.rewrite(
        "src/automaticdb/web/namer.py", "UPDATE load.guess SET tries = 0", "SELECT 1 --"
    )
    new = program.release("고친 버전")
    answer = server.command("update")
    assert answer.returncode == 0, answer.stderr
    assert (program.head, _version(server), _count(server)) == (new, "2.0", 40)


def test_a_failed_migration_is_undone(program: Program, server: Server) -> None:
    old = program.head
    program.add_migration("DROP TABLE load.guess; SELECT 1/0;")
    program.release("틀린 마이그레이션")
    answer = server.command("update")
    assert answer.returncode == 1
    assert "division by zero" in answer.stderr
    assert (program.head, _count(server), _copies(server)) == (old, 40, [])


@pytest.mark.parametrize("asked", [signal.SIGINT, signal.SIGKILL])
def test_an_interrupted_update_is_undone(
    program: Program, server: Server, asked: signal.Signals
) -> None:
    old, version = program.head, _version(server)
    program.name_version("2.0")
    program.add_migration("DELETE FROM access.session;")
    # 시험하는 동안 멈춰 있는다.
    program.rewrite(_WEB, _FIRST, "    input()\n")
    program.release("답하지 않는 버전")
    updating = subprocess.Popen(
        [server.python, "-m", "automaticdb", "update", "--home", str(server.home)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    applied = server.home / "postgres" / "setup.json"
    wait_for(
        lambda: (
            _copies(server) == ["data.before"]
            and applied.exists()
            and _ADDED in json.loads(applied.read_text())
        ),
        "새 버전을 시험하기",
    )
    # 그동안 적는 것은 되돌릴 때 없어지므로 받지 않는다.
    for command in ("status", "stop", "sample", "setup-code"):
        refused = server.command(command)
        assert (refused.returncode, "업데이트하고 있습니다" in refused.stderr) == (1, True)
    # 이때 켠 것은 업데이트가 끝나기를 기다린다.
    other = program.server()
    other.launch()
    wait_for(lambda: "업데이트가 끝나면" in other.output.read_text(), "기다리기")

    updating.send_signal(asked)
    assert updating.wait(60) == (1 if asked == signal.SIGINT else -asked)
    wait_for(server.healthy, "이전 버전을 다시 켜기")
    wait_for(other.healthy, "기다리던 것이 켜지기")
    assert (program.head, _version(server)) == (old, version)
    assert _count(server) == 40
    assert _copies(server) == []


def test_changed_files_are_not_overwritten(program: Program, server: Server) -> None:
    web = pids_of(server, "automaticdb.web")
    old = program.head
    program.name_version("2.0")
    program.release("새 버전")
    mine = program.folder / "src" / "automaticdb" / "say.py"
    text = mine.read_text() + "\n# 내가 고친 것\n"
    mine.write_text(text)
    answer = server.command("update")
    assert answer.returncode == 1
    assert "- src/automaticdb/say.py" in answer.stderr
    assert (mine.read_text(), program.head) == (text, old)
    assert pids_of(server, "automaticdb.web") == web

    # 새 버전에 같은 이름의 파일이 있으면, 이 폴더에만 있던 파일도 그대로 둔다.
    _git(program.folder, "restore", ".")
    (program.origin / "메모.txt").write_text("새 버전의 것")
    program.release("파일을 더한다")
    note = program.folder / "메모.txt"
    note.write_text("내 것")
    answer = server.command("update")
    assert answer.returncode == 1
    assert "메모.txt" in answer.stderr
    assert (note.read_text(), program.head) == ("내 것", old)
    wait_for(server.healthy, "이전 버전을 다시 켜기")

    # 이 폴더에서 커밋했거나 다른 브랜치를 쓰고 있으면 서버를 멈추지도 않는다.
    web = pids_of(server, "automaticdb.web")
    note.unlink()
    _git(program.folder, "commit", "--quiet", "--allow-empty", "--message", "내 커밋")
    assert "이 폴더에만 있는 커밋이 1개" in server.command("update").stderr
    _git(program.folder, "switch", "--quiet", "--create", "mine")
    assert "main 브랜치에서만" in server.command("update").stderr
    assert pids_of(server, "automaticdb.web") == web


def test_only_the_program_is_replaced_when_nothing_runs(program: Program) -> None:
    server = program.server()
    server.start()
    server.register()
    assert server.command("sample").returncode == 0
    program.name_version("2.0")
    program.add_migration("CREATE TABLE access.fresh ();")
    new = program.release("새 버전")

    # 다른 데이터 폴더로 실행 중인 것이 쓰는 파일은 바꾸지 않는다.
    empty = program.server()
    answer = empty.command("update")
    assert answer.returncode == 1
    assert "--home" in answer.stderr
    assert _count(server) == 40
    server.stop()

    # 갑자기 꺼진 업데이트가 남긴 것이 있으면 그것부터 되돌린다.
    layout = find_layout(server.home)
    shutil.copytree(layout.data, layout.kept)
    if DEDICATED:
        subprocess.run(["chown", "-R", f"{layout.db_account}:", layout.kept], check=True)
    shutil.rmtree(layout.data / "base")
    answer = server.command("update")
    assert answer.returncode == 0, answer.stderr
    assert "`automaticdb start`로 실행하세요" in answer.stdout
    assert not server.home.joinpath("postgres", "data", "postmaster.pid").exists()
    server.start()
    assert (program.head, _version(server), _count(server)) == (new, "2.0", 40)


def test_a_server_too_old_to_come_back_is_left_alone(program: Program, server: Server) -> None:
    program.name_version("2.0")
    program.release("새 버전")
    record = server.home / "supervisor.json"
    kept = json.loads(record.read_text())
    record.write_text(json.dumps({"pid": kept["pid"], "port": kept["port"]}))
    answer = server.command("update")
    assert answer.returncode == 1
    assert "automaticdb stop" in answer.stderr
    assert server.healthy()

    # 새 버전을 직접 받아 두고 다시 시작하지 않은 것도 알린다.
    record.write_text(json.dumps(kept))
    _git(program.folder, "pull", "--quiet", "--ff-only")
    answer = server.command("update")
    assert answer.returncode == 1
    assert "실행 중인 서버는 이전 버전입니다" in answer.stderr


def test_the_bundled_postgres_follows_the_program(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    binaries = find_binaries()
    monkeypatch.delenv("AUTOMATICDB_PG_BIN")
    fetch = (
        "from pathlib import Path\n"
        'VERSION = "18.999-1"\n'
        "target = Path(__file__).parents[1] / 'src' / 'automaticdb' / '_postgres'\n"
        "target.mkdir()\n"
        f"(target / 'bin').symlink_to({str(binaries)!r})\n"
        "(target / 'fresh').touch()\n"
    )
    bundled = program.folder / "src" / "automaticdb" / "_postgres"
    bundled.mkdir()
    (bundled / "bin").symlink_to(binaries)
    server = program.server()
    server.start()
    (program.origin / "tools" / "fetch_postgres.py").write_text(fetch)
    program.rewrite(_WEB, _FIRST, "    boom()\n")
    program.release("켜지지 않는 버전")
    assert server.command("update").returncode == 1
    assert not (bundled / "fresh").exists()

    program.rewrite(_WEB, "    boom()\n", _FIRST)
    program.release("새 PostgreSQL을 쓰는 버전")
    answer = server.command("update")
    assert answer.returncode == 0, answer.stderr
    assert "PostgreSQL 18.999" in answer.stdout
    assert (bundled / "fresh").exists()
    assert program.leftovers == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS의 launchd를 시험한다")
def test_a_server_started_at_login_stays_with_launchd(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = program.server()
    name = f"automaticdb.test.{server.port}"
    domain = f"gui/{os.getuid()}"
    script = program.folder / ".venv" / "bin" / "automaticdb"
    place = ["--home", str(server.home), "--port", str(server.port)]
    settings = program.base / f"{name}.plist"
    settings.write_bytes(
        plistlib.dumps(
            {
                "Label": name,
                "ProgramArguments": [
                    UV,
                    "run",
                    "--frozen",
                    "--no-dev",
                    script.name,
                    "start",
                    *place,
                ],
                "WorkingDirectory": str(program.folder),
                "EnvironmentVariables": {"AUTOMATICDB_PG_BIN": str(find_binaries())},
                "KeepAlive": True,
                "RunAtLoad": True,
                "StandardErrorPath": str(server.output),
            }
        )
    )

    def launched() -> str:
        """launchd가 켠 프로세스의 번호와, 켠 횟수."""
        told = _run("launchctl", "print", f"{domain}/{name}", cwd=program.base)
        lines = [line.strip() for line in told.splitlines()]
        return " ".join(line for line in lines if line.startswith(("pid = ", "runs = ")))

    def answers() -> bool:
        try:
            return server.call("/v1/health")[0] == 200
        except OSError:
            return False

    _run("launchctl", "bootstrap", domain, settings, cwd=program.base)
    try:
        wait_for(answers, "launchd로 켜기")
        before = launched()
        assert "pid = " in before
        program.name_version("2.0")
        program.add_migration("CREATE TABLE access.fresh ();")
        program.release("새 버전")
        # 업데이트하는 터미널에는 없는, 서버의 설정으로 시험한다.
        monkeypatch.delenv("AUTOMATICDB_PG_BIN")
        answer = server.command("update")
        assert answer.returncode == 0, answer.stderr + server.output.read_text()
        assert (_version(server), launched()) == ("2.0", before)
    finally:
        _run("launchctl", "bootout", f"{domain}/{name}", cwd=program.base)
        wait_for(lambda: not answers(), "launchd로 끄기")
