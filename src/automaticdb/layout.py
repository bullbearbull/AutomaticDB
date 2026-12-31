"""폴더와 운영체제 계정의 자리.

두 가지 방식으로 돈다.

- **전용 계정**: 관리자 권한으로 켠다. DB, 웹, 집행, AI, 확장이 서로 다른 운영체제 계정으로
  돌고, 데이터 폴더는 DB 계정만 읽는다. 같은 PC의 다른 프로그램은 DB에 붙을 수 없다.
- **사용자 계정**: 보통 사용자가 켠다. 모두 그 사용자의 계정으로 돈다. 그 사용자가 켠 다른
  프로그램도 데이터를 읽고 바꿀 수 있으므로 화면에 알린다.
"""

from __future__ import annotations

import os
import pwd
import sys
from dataclasses import dataclass
from pathlib import Path

from automaticdb.errors import SetupError
from automaticdb.extension.known import EXTENSIONS

DATABASE = "automaticdb"

DB_ACCOUNT = "automaticdb-db"
WEB_ACCOUNT = "automaticdb-web"
KEEPER_ACCOUNT = "automaticdb-keeper"
#: 이름을 지어 주는 AI. DB에 로그인하지 못한다.
AI_ACCOUNT = "automaticdb-ai"
#: 확장을 받아서 놓는 계정과, 확장마다의 계정. DB에 로그인하지 못한다.
INSTALL_ACCOUNT = "automaticdb-install"
EXTENSION_ACCOUNTS = {key: f"automaticdb-{key}" for key in EXTENSIONS}
#: 이 프로그램이 쓰는 계정 전부.
ACCOUNTS = (
    DB_ACCOUNT,
    WEB_ACCOUNT,
    KEEPER_ACCOUNT,
    AI_ACCOUNT,
    INSTALL_ACCOUNT,
    *EXTENSION_ACCOUNTS.values(),
)

#: 소켓 파일 경로의 한도. macOS가 104바이트로 가장 짧다(끝의 0 포함).
_MAX_SOCKET_PATH = 103


@dataclass(frozen=True)
class Layout:
    home: Path
    db_account: str
    web_account: str
    keeper_account: str
    #: 앞선 판에서 계정을 만들었으면 없다. 그때는 AI 없이 돈다.
    ai_account: str | None
    #: 확장을 놓는 계정과, 확장마다 켜는 계정. 앞선 판에서 계정을 만들었으면 없다.
    install_account: str | None
    extension_accounts: dict[str, str]

    @property
    def dedicated(self) -> bool:
        """DB와 웹이 서로 다른 운영체제 계정으로 도는가."""
        return self.db_account != self.web_account

    @property
    def private(self) -> Path:
        """DB 계정만 들어가는 폴더."""
        return self.home / "postgres"

    @property
    def data(self) -> Path:
        return self.private / "data"

    @property
    def kept(self) -> Path:
        """새 버전을 시험하기 전에 떼어 둔 `data`의 복사본. 있으면 이쪽이 진짜다.

        이전 버전의 `update`가 만들고 새 버전도 켤 때 찾으므로, 이름을 바꾸지 않는다.
        """
        return self.private / "data.before"

    @property
    def unfinished_copy(self) -> Path:
        """복사하는 중인 것. 다 되면 `kept`로 옮긴다."""
        return self.private / "data.copy"

    @property
    def dropped(self) -> Path:
        """지우는 중인 것."""
        return self.private / "data.drop"

    @property
    def admin_socket(self) -> Path:
        """설치와 판 올리기 때만 쓰는 소켓의 폴더."""
        return self.private / "admin"

    @property
    def log(self) -> Path:
        """PostgreSQL의 기록."""
        return self.private / "log"

    @property
    def setup_record(self) -> Path:
        return self.private / "setup.json"

    @property
    def socket(self) -> Path:
        """미들웨어가 DB에 붙는 소켓의 폴더."""
        return self.home / "run"

    @property
    def keys(self) -> Path:
        """집행 계정만 들어가는 폴더. 가린 번호를 여는 열쇠를 둔다."""
        return self.home / "keys"

    @property
    def ai(self) -> Path:
        """AI 계정의 폴더. 모델 파일과, 웹이 부탁하는 소켓을 둔다."""
        return self.home / "ai"

    @property
    def ai_socket(self) -> Path:
        return self.ai / "ask.sock"

    @property
    def extensions(self) -> Path:
        """확장의 폴더. 안의 폴더마다 쓰는 계정이 다르다."""
        return self.home / "extensions"

    @property
    def order_socket(self) -> Path:
        """집행이 확장을 놓거나 지우라고 시키는 소켓."""
        return self.extensions / "order" / "order.sock"

    @property
    def lock(self) -> Path:
        return self.home / "supervisor.json"

    def check(self) -> None:
        folders = (self.socket, self.admin_socket)
        for path in (*(one / ".s.PGSQL.5432" for one in folders), self.order_socket):
            if len(os.fsencode(path)) > _MAX_SOCKET_PATH:
                raise SetupError(
                    f"폴더의 경로가 너무 깁니다: {self.home}\n--home으로 더 짧은 폴더를 고르세요."
                )


def current_account() -> str:
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        raise SetupError("지금 계정의 이름을 알 수 없습니다.") from None


def account_exists(name: str) -> bool:
    try:
        pwd.getpwnam(name)
    except KeyError:
        return False
    return True


def default_home(*, dedicated: bool) -> Path:
    if sys.platform == "darwin":
        base = Path("/Library") if dedicated else Path.home() / "Library"
        return base / "Application Support" / "AutomaticDB"
    if dedicated:
        return Path("/var/lib/automaticdb")
    chosen = os.environ.get("XDG_DATA_HOME", "")
    # 상대 경로는 켠 폴더에 따라 달라지므로 기본 자리로 본다.
    data_home = Path(chosen) if Path(chosen).is_absolute() else Path.home() / ".local" / "share"
    return data_home / "automaticdb"


def find_layout(home: Path | None) -> Layout:
    """지금 계정에 맞는 자리를 고른다. 관리자이면 전용 계정으로, 아니면 사용자 계정으로 돈다."""
    if os.geteuid() == 0:
        missing = [n for n in (DB_ACCOUNT, WEB_ACCOUNT, KEEPER_ACCOUNT) if not account_exists(n)]
        if missing and sys.platform == "darwin":
            raise SetupError("macOS에서는 아직 관리자 권한으로 돌지 않습니다. sudo 없이 켜세요.")
        if missing:
            raise SetupError(
                "이 프로그램의 전용 계정이 없습니다: " + ", ".join(missing) + "\n"
                "먼저 `automaticdb setup-accounts`를 실행하세요."
            )
        has_extensions = all(
            account_exists(n) for n in (INSTALL_ACCOUNT, *EXTENSION_ACCOUNTS.values())
        )
        layout = Layout(
            home=(home or default_home(dedicated=True)).resolve(),
            db_account=DB_ACCOUNT,
            web_account=WEB_ACCOUNT,
            keeper_account=KEEPER_ACCOUNT,
            ai_account=AI_ACCOUNT if account_exists(AI_ACCOUNT) else None,
            install_account=INSTALL_ACCOUNT if has_extensions else None,
            extension_accounts=EXTENSION_ACCOUNTS if has_extensions else {},
        )
    else:
        me = current_account()
        layout = Layout(
            home=(home or default_home(dedicated=False)).resolve(),
            db_account=me,
            web_account=me,
            keeper_account=me,
            ai_account=me,
            install_account=me,
            extension_accounts=dict.fromkeys(EXTENSIONS, me),
        )
    layout.check()
    return layout
