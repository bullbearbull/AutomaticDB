"""가린 번호를 여는 열쇠. DB와 떨어진 폴더에 두고 집행 계정만 읽는다.

`automaticdb number-key`가 이 모듈을 집행 계정으로 돌려, 사람이 따로 보관할 글자로 보여 주거나
보관해 둔 것을 되살린다. 열쇠를 잃으면 원래 값은 누구도 다시 볼 수 없다.
"""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

import psycopg

from automaticdb.keeper.database import connect, record
from automaticdb.layout import Layout
from automaticdb.loading.sealing import key_name, new_private_key, public_part
from automaticdb.process import say

_BYTES = 32


def _path(folder: Path, name: str) -> Path:
    return folder / f"{name}.key"


def read(folder: Path, name: str) -> bytes | None:
    """여는 열쇠. 없거나 다른 것이면 None."""
    try:
        private = _path(folder, name).read_bytes()
    except FileNotFoundError:
        return None
    if len(private) != _BYTES or key_name(public_part(private)) != name:
        return None
    return private


def _write(folder: Path, private: bytes) -> str:
    """반쯤 적힌 파일이 남지 않게, 다른 이름으로 다 적고 나서 옮긴다."""
    name = key_name(public_part(private))
    unfinished = _path(folder, f"{name}.new")
    unfinished.unlink(missing_ok=True)
    file = os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    try:
        os.write(file, private)
        os.fsync(file)
    finally:
        os.close(file)
    unfinished.rename(_path(folder, name))
    place = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(place)
    finally:
        os.close(place)
    return name


def prepare(conn: psycopg.Connection, folder: Path) -> None:
    """처음이면 열쇠를 만들고, 아니면 있는지 확인한다. 잃어버린 것을 새것으로 바꾸지 않는다."""
    with conn.transaction():
        rows = conn.execute("SELECT key_id FROM load.number_key").fetchall()
        if not rows:
            # 만든 뒤 DB에 적기 전에 꺼졌으면 그 파일을 쓴다.
            left = [n for p in sorted(folder.glob("*.key")) if read(folder, n := p.stem)]
            name = left[0] if left else _write(folder, new_private_key())
            private = read(folder, name)
            if private is None:
                raise OSError(f"저장한 암호화 키를 다시 읽지 못했습니다: {folder}")
            conn.execute(
                "INSERT INTO load.number_key (key_id, public_key, available) VALUES (%s, %s, true)",
                [name, public_part(private)],
            )
            return
        for (name,) in rows:
            available = read(folder, name) is not None
            conn.execute(
                "UPDATE load.number_key SET available = %s WHERE key_id = %s", [available, name]
            )
            if not available:
                say(
                    f"가려진 번호의 암호화 키({name})가 없습니다: {folder}\n"
                    "`automaticdb number-key --restore`를 실행하고, 보관해 둔 키를 입력하세요."
                )


def _spell(private: bytes) -> str:
    text = base64.b32encode(private).decode().rstrip("=")
    return "-".join(text[i : i + 4] for i in range(0, len(text), 4))


def _unspell(text: str) -> bytes | None:
    plain = "".join(char for char in text.upper() if char.isalnum())
    try:
        private = base64.b32decode(plain + "=" * (-len(plain) % 8))
    except ValueError:
        # 한글 자판인 채로 친 것도 여기로 온다.
        return None
    return private if len(private) == _BYTES else None


def command(layout: Layout, *, restore: bool) -> list[str]:
    """이 일을 할 프로세스의 명령. 되살릴 때는 적어 둔 글자를 표준 입력으로 받는다."""
    kind = "restore" if restore else "show"
    places = [str(layout.socket), str(layout.keys)]
    return [sys.executable, "-m", "automaticdb.keeper.number_key", *places, kind]


def _show(conn: psycopg.Connection, folder: Path) -> int:
    row = conn.execute(
        "SELECT key_id FROM load.number_key ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    private = read(folder, row[0]) if row else None
    if row is None or private is None:
        print(
            "이 PC에 암호화 키가 없습니다. --restore를 붙여 실행하고, 보관해 둔 키를 입력하세요.",
            file=sys.stderr,
        )
        return 1
    with conn.transaction():
        conn.execute("UPDATE load.number_key SET shown_at = now() WHERE key_id = %s", [row[0]])
        record(
            conn,
            None,
            "number_key.show",
            {"key_id": row[0]},
            "가려진 번호의 암호화 키를 표시했습니다.",
        )
    print(f"암호화 키: {_spell(private)}")
    print("종이나 비밀번호 관리 프로그램에 보관하세요. DB 백업과 같은 곳에 두지 마세요.")
    print("이 키를 잃어버리면 가려진 번호의 원래 값을 다시 볼 수 없습니다.")
    return 0


def _restore(conn: psycopg.Connection, folder: Path, text: str) -> int:
    private = _unspell(text)
    name = key_name(public_part(private)) if private else None
    known = conn.execute("SELECT 1 FROM load.number_key WHERE key_id = %s", [name]).fetchone()
    if private is None or name is None or known is None:
        print("이 데이터의 암호화 키가 아닙니다. 보관해 둔 키를 다시 확인하세요.", file=sys.stderr)
        return 1
    if read(folder, name) is None:
        _path(folder, name).unlink(missing_ok=True)
        _write(folder, private)
    with conn.transaction():
        conn.execute("UPDATE load.number_key SET available = true WHERE key_id = %s", [name])
        record(
            conn,
            None,
            "number_key.restore",
            {"key_id": name},
            "가려진 번호의 암호화 키를 복구했습니다.",
        )
    print("암호화 키를 복구했습니다.")
    return 0


def main() -> int:
    socket, folder, kind = sys.argv[1:]
    try:
        with connect(socket) as conn:
            if kind == "restore":
                return _restore(conn, Path(folder), sys.stdin.read())
            return _show(conn, Path(folder))
    except psycopg.OperationalError:
        print(
            "데이터베이스에 연결하지 못했습니다. 먼저 `automaticdb start`로 실행하세요.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
