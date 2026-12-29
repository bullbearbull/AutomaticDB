"""함께 넣은 PostgreSQL을 찾고, 켜는 명령과 접속 규칙을 만든다."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from automaticdb.errors import SetupError
from automaticdb.layout import DATABASE, Layout

MAJOR = 18

#: 설치, 판 올리기, 복구 때만 쓰는 최고 관리자. 평소에는 로그인을 막아 둔다.
ADMIN_ROLE = "automaticdb_admin"
#: 웹이 업무 데이터를 읽는 DB 계정.
READER_ROLE = "internal_reader"
#: 집행이 표를 만들고 바꾸는 DB 계정.
WRITER_ROLE = "schema_writer"
#: 웹이 로그인 상태를 적는 DB 계정.
STATE_ROLE = "web_state"
#: 집행이 사람, 기기, 토큰을 바꾸는 DB 계정.
ACCESS_ROLE = "access_writer"
#: 웹이 받은 행을 넣고 되돌리는 DB 계정.
LOADER_ROLE = "loader"

#: 웹 워커 하나가 DB 계정마다 여는 접속의 한도.
WEB_POOL_SIZE = 5

_OFF_LIMIT_S = 60.0

_BUNDLED = Path(__file__).parent / "_postgres" / "bin"
_SYSTEM = (Path(f"/usr/lib/postgresql/{MAJOR}/bin"), Path(f"/usr/pgsql-{MAJOR}/bin"))


def find_binaries() -> Path:
    """PostgreSQL 실행 파일의 폴더. 함께 넣은 것을 먼저 쓴다."""
    chosen = os.environ.get("AUTOMATICDB_PG_BIN")
    for folder in (Path(chosen),) if chosen else (_BUNDLED, *_SYSTEM):
        if (folder / "postgres").is_file():
            _check_version(folder)
            return folder
    raise SetupError(
        f"PostgreSQL {MAJOR}을 찾지 못했습니다.\n"
        "macOS에서는 `python tools/fetch_postgres.py`로 받고, 리눅스에서는 PostgreSQL이 내는 "
        f"패키지(postgresql-{MAJOR})를 설치하세요.\n"
        "다른 곳에 있으면 AUTOMATICDB_PG_BIN에 실행 파일의 폴더를 적으세요."
    )


def _check_version(folder: Path) -> None:
    answer = subprocess.run(
        [str(folder / "postgres"), "--version"], capture_output=True, text=True, check=False
    )
    words = answer.stdout.split()
    if answer.returncode != 0 or len(words) < 3 or words[2].split(".")[0] != str(MAJOR):
        found = answer.stdout.strip() or answer.stderr.strip()
        raise SetupError(f"PostgreSQL {MAJOR}이 필요합니다. {folder}에 있는 것: {found}")


def child_environment(**extra: str) -> dict[str, str]:
    """자식 프로세스에 줄 환경 변수.

    부모의 것을 물려주지 않는다. `PGHOST`나 `PGOPTIONS` 같은 것이 접속할 곳을 바꾸기 때문이다.
    """
    return {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "PYTHONUTF8": "1", **extra}


def web_connections(workers: int) -> int:
    """웹이 가장 많이 열 때의 접속 수."""
    # AI에게 묻는 동안 하나를 더 쓴다.
    return workers * (WEB_POOL_SIZE * 3 + 1)


def server_command(
    binaries: Path,
    layout: Layout,
    *,
    admin: bool = False,
    connections: int = 0,
    timezone: str = "UTC",
) -> list[str]:
    """PostgreSQL을 켜는 명령.

    설정을 파일에 두지 않고 모두 여기에서 넘긴다. 데이터 폴더의 설정 파일보다 이쪽이 앞선다.
    `admin`이면 DB 계정만 들어가는 폴더의 소켓으로 열고 최고 관리자만 받는다.
    """
    rules = layout.private / ("admin_hba.conf" if admin else "hba.conf")
    settings = {
        # 네트워크로는 열지 않는다. 파일 소켓으로만 붙는다.
        "listen_addresses": "",
        "unix_socket_directories": f'"{layout.admin_socket if admin else layout.socket}"',
        "port": "5432",
        "hba_file": str(rules),
        "ident_file": str(layout.private / "ident.conf"),
        "cluster_name": "automaticdb",
        "datestyle": "ISO, YMD",
        # 시각에 붙는 시간대. 저장한 때는 이것과 상관없이 같다.
        "timezone": timezone,
        "max_connections": str(max(50, connections)),
        # 오류 문구와 문장에는 데이터의 값이 섞인다. 서버의 로그에 남기지 않는다.
        "log_min_messages": "log",
        "log_min_error_statement": "panic",
        "log_statement": "none",
        "log_min_duration_statement": "-1",
        # 요일마다 파일 하나에 적고, 한 주가 지나면 덮어쓴다.
        "logging_collector": "on",
        "log_destination": "stderr",
        "log_directory": str(layout.log),
        "log_filename": "postgresql-%a.log",
        "log_truncate_on_rotation": "on",
        "log_rotation_age": "1d",
        "log_rotation_size": "0",
    }
    command = [str(binaries / "postgres"), "-D", str(layout.data)]
    for name, value in settings.items():
        command += ["-c", f"{name}={value}"]
    return command


def write_access_rules(layout: Layout) -> None:
    """누가 어느 DB 계정으로 붙을 수 있는지를 적는다.

    비밀번호가 없다. 운영체제가 알려 주는 계정을 보고 가린다(`peer`). 적히지 않은 것은 모두
    거절한다. 최고 관리자는 평소의 규칙에 없다.
    """
    _write(
        layout.private / "hba.conf",
        [
            *(
                f"local {DATABASE} {role} peer map=automaticdb"
                for role in (READER_ROLE, STATE_ROLE, LOADER_ROLE, WRITER_ROLE, ACCESS_ROLE)
            ),
            "local all all reject",
        ],
    )
    _write(
        layout.private / "admin_hba.conf",
        [f"local all {ADMIN_ROLE} peer map=automaticdb_admin", "local all all reject"],
    )
    _write(
        layout.private / "ident.conf",
        [
            f"automaticdb {_quote(layout.web_account)} {READER_ROLE}",
            f"automaticdb {_quote(layout.web_account)} {STATE_ROLE}",
            f"automaticdb {_quote(layout.web_account)} {LOADER_ROLE}",
            f"automaticdb {_quote(layout.keeper_account)} {WRITER_ROLE}",
            f"automaticdb {_quote(layout.keeper_account)} {ACCESS_ROLE}",
            f"automaticdb_admin {_quote(layout.db_account)} {ADMIN_ROLE}",
        ],
    )


def find_running(data: Path) -> int | None:
    """이 데이터 폴더를 쓰고 있는 PostgreSQL의 프로세스 번호.

    갑자기 꺼지면 파일에 적힌 번호를 다른 프로그램이 쓰고 있을 수 있으므로, 켠 명령도 본다.
    """
    try:
        first = (data / "postmaster.pid").read_text(encoding="utf-8").splitlines()[0]
        # 단독 모드는 음수로 적는다.
        pid = abs(int(first))
    except (FileNotFoundError, IndexError, ValueError):
        return None
    return pid if str(data) in _command_of(pid) else None


def _command_of(pid: int) -> str:
    """그 프로세스를 켠 명령. 없는 프로세스이면 빈 글."""
    if Path("/proc/self").exists():
        try:
            words = Path(f"/proc/{pid}/cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            return ""
        return os.fsdecode(words.replace(b"\0", b" "))
    return subprocess.run(
        ["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout


def wait_until_off(data: Path) -> None:
    """이 데이터 폴더를 쓰는 PostgreSQL이 없어질 때까지 기다린다."""
    deadline = time.monotonic() + _OFF_LIMIT_S
    while (pid := find_running(data)) is not None:
        if time.monotonic() > deadline:
            raise SetupError(f"앞서 켠 PostgreSQL이 꺼지지 않습니다. 프로세스 번호: {pid}")
        time.sleep(0.1)


def _quote(account: str) -> str:
    if '"' in account or "\n" in account or account.startswith("/"):
        raise SetupError(f"이 운영체제 계정의 이름은 쓸 수 없습니다: {account}")
    return f'"{account}"'


def _write(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)


def is_ready(layout: Layout, server: subprocess.Popen[bytes]) -> bool:
    """이 서버가 접속을 받고 있는가.

    접속해 보지 않고 PostgreSQL이 스스로 적는 파일을 읽는다. 여덟째 줄이 상태다.
    """
    try:
        lines = (layout.data / "postmaster.pid").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return False
    return len(lines) >= 8 and lines[0] == str(server.pid) and lines[7].strip() == "ready"
