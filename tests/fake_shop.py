"""PyPI인 척한다. 확장인 척하는 작은 프로그램을 만들어 주고, 출처는 적어 둔 대로 답한다.

프로그램에는 시험을 위한 길을 두지 않는다. 이 파일이 AutomaticDB를 켜면서, 확장을 놓는 프로세스가
인터넷에 묻는 자리만 바꾼다. 환경을 만들고 채우고 켜는 것은 진짜 그대로 한다.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

_LIBRARY = "adb_test_library-1.0-py3-none-any.whl"

#: 확장인 척하는 프로그램. `read`로 파일이 열리는지, `write`로 폴더에 쓸 수 있는지, `connect`로
#: 소켓에 닿는지, `link`로 파일을 제 폴더에 이어 붙일 수 있는지 답한다. `spawn`이면 다른 것도 켠다.
_PROGRAM = """
import http.server, json, os, pathlib, socket, socketserver, subprocess, sys, urllib.parse
import adb_test_library

VERSION, HOW = {version!r}, {how!r}

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        if asked.get("token") != os.environ["AUTOETL_UI_TOKEN"]:
            self.send_response(403); self.end_headers(); return
        told = {{"version": VERSION, "uid": os.getuid(), "names": sorted(os.environ)}}
        if "read" in asked:
            told["read"] = attempt(lambda: open(asked["read"], "rb").close())
        if "list" in asked:
            told["list"] = attempt(lambda: os.listdir(asked["list"]))
        if "write" in asked:
            told["write"] = attempt(lambda: pathlib.Path(asked["write"], "mark").touch())
        if "connect" in asked:
            line = socket.socket(socket.AF_UNIX)
            told["connect"] = attempt(lambda: line.connect(asked["connect"]))
        if "link" in asked:
            told["link"] = attempt(lambda: os.link(asked["link"], "linked"))
        if "spawn" in asked:
            told["spawn"] = spawn()
        if "die" in asked:
            os._exit(1)
        body = f"<title>ETL {{VERSION}}</title><p id=told>{{json.dumps(told)}}</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_):
        pass

class Server(socketserver.ThreadingTCPServer):
    # `HTTPServer`는 켤 때 이 PC의 이름을 찾는다. GitHub의 macOS에서는 35초가 걸린다.
    allow_reuse_address = daemon_threads = True

def spawn():
    sleep = ["sleep", "600"]
    own = [subprocess.Popen(sleep, start_new_session=apart).pid for apart in (False, True)]
    # 어미가 먼저 끝난 것. 무리까지 따로 두면 리눅스에서만 찾을 수 있다.
    for apart in (False, True) if sys.platform == "linux" else (False,):
        command = ["sh", "-c", "sleep 600 >/dev/null & echo $!"]
        own.append(int(subprocess.check_output(command, start_new_session=apart)))
    return own

def attempt(work):
    try:
        work()
    except OSError:
        return False
    return True

def main():
    if sys.argv[1:] == ["--version"]:
        if HOW == "broken" or pathlib.Path.home().joinpath("not now").exists():
            sys.exit("시험 삼아 켜지지 않는다")
        print("autoetl", "0.0.1" if HOW == "other version" else VERSION)
        return
    if HOW == "dies":
        sys.exit(1)
    (pathlib.Path.home() / "history").write_text(VERSION)
    port = int(sys.argv[sys.argv.index("--port") + 1])
    Server(("127.0.0.1", port), Handler).serve_forever()
"""


class Shelf:
    """시험이 채우는 진열대. 확장을 놓는 프로세스가 부를 때마다 다시 읽는다."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir()
        # 확장을 놓는 계정이 저장소를 읽지 못할 수 있어 베껴 둔다.
        self.code = folder / "fake_shop.py"
        shutil.copyfile(__file__, self.code)
        self._releases: list[dict[str, Any]] = []
        self._mood = ""
        _write_wheel(folder / _LIBRARY, "adb_test_library", "1.0", {"adb_test_library.py": ""})
        self._save()

    def put(self, version: str, how: str = "", **manifest: Any) -> str:
        """`version`을 내놓는다. `how`로 고장 난 것을, `manifest`로 맞지 않는 것을 만든다."""
        told = {
            "contract": 1,
            "python": ">=3.10",
            "requirements": "autoetl/extension/requirements.txt",
            "commands": {
                "version": ["--version"],
                "screen": ["ui", "--host", "127.0.0.1", "--port", "{port}"],
            },
        } | manifest
        library = hashlib.sha256((self.folder / _LIBRARY).read_bytes()).hexdigest()
        file = self.folder / f"automaticetl-{version}-py3-none-any.whl"
        _write_wheel(
            file,
            "automaticetl",
            version,
            {
                "autoetl/__init__.py": "",
                "autoetl/cli.py": _PROGRAM.format(version=version, how=how),
                "autoetl/extension/manifest.json": json.dumps(told),
                "autoetl/extension/requirements.txt": (
                    f"adb-test-library==1.0 \\\n    --hash=sha256:{library}\n"
                ),
            },
            entry="[console_scripts]\nautoetl = autoetl.cli:main\n",
        )
        self._releases.append({"file": file.name, "withdrawn": False, "genuine": how != "forged"})
        self._save()
        return hashlib.sha256(file.read_bytes()).hexdigest()

    def withdraw(self, version: str) -> None:
        for one in self._releases:
            if one["file"].startswith(f"automaticetl-{version}-"):
                one["withdrawn"] = True
        self._save()

    def feel(self, mood: str) -> None:
        """`offline`이면 닿지 않고, `slow`이면 딸린 것을 받는 데서 멈춰 있고, 비우면 보통이다.

        `stuck`이면 `slow`와 같지만 멈추라고 해도 몇 초 더 멈춰 있다.
        """
        self._mood = mood
        self._save()

    def _save(self) -> None:
        text = json.dumps({"mood": self._mood, "releases": self._releases})
        fresh = self.folder / "shelf.new"
        fresh.write_text(text)
        fresh.replace(self.folder / "shelf.json")


def _write_wheel(
    file: Path, name: str, version: str, files: dict[str, str], entry: str = ""
) -> None:
    about = f"{name}-{version}.dist-info"
    inside = files | {
        f"{about}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{about}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    if entry:
        inside[f"{about}/entry_points.txt"] = entry
    record = "".join(
        f"{path},sha256={_short(text)},{len(text.encode())}\n" for path, text in inside.items()
    )
    with zipfile.ZipFile(file, "w") as package:
        for path, text in (inside | {f"{about}/RECORD": f"{record}{about}/RECORD,,\n"}).items():
            package.writestr(path, text)


def _short(text: str) -> str:
    digest = hashlib.sha256(text.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# --- AutomaticDB를 켤 때 ---


def _start(folder: Path) -> None:
    from automaticdb import cli, supervisor

    made = supervisor._extension_children

    def children(*args: Any, **words: Any) -> Any:
        install, *runners = made(*args, **words)
        own = install.command[3:]
        install.command = [sys.executable, str(folder / "fake_shop.py"), str(folder), *own]
        return [install, *runners]

    supervisor._extension_children = children
    raise SystemExit(cli.main())


def _install(folder: Path) -> None:
    from packaging.utils import parse_wheel_filename

    from automaticdb.extension import install, place, proof, shop

    def shelf() -> dict[str, Any]:
        told: dict[str, Any] = json.loads((folder / "shelf.json").read_text())
        if told["mood"] == "offline":
            raise shop.NotReached("pypi.example: 닿지 않음")
        return told

    def list_releases(*_: Any) -> list[shop.Release]:
        return [
            shop.Release(
                version=parse_wheel_filename(one["file"])[1],
                file=one["file"],
                url="",
                sha256=hashlib.sha256((folder / one["file"]).read_bytes()).hexdigest(),
                released_at="2026-12-30T01:02:03+00:00",
                withdrawn=one["withdrawn"],
            )
            for one in shelf()["releases"]
        ]

    def fetch(release: shop.Release, into: Path, _stop: threading.Event) -> Path:
        return Path(shutil.copy(folder / release.file, into))

    def check(file: Path, *_: Any) -> None:
        if not next(one for one in shelf()["releases"] if one["file"] == file.name)["genuine"]:
            raise proof.NotGenuine("시험")

    def fetch_libraries(_place: Path, _listed: Path, kept: Path, stop: threading.Event) -> None:
        mood = shelf()["mood"]
        if mood in ("slow", "stuck"):
            stop.wait()
            time.sleep(4 if mood == "stuck" else 0)
            raise shop.Stopped
        shutil.copy(folder / _LIBRARY, kept)

    for module, name, instead in (
        (shop, "list_releases", list_releases),
        (shop, "fetch", fetch),
        (shop, "read_proof", lambda *_: b""),
        (proof, "check", check),
        (place, "fetch", fetch_libraries),
    ):
        setattr(module, name, instead)
    install.main()


if __name__ == "__main__":
    own = Path(__file__).parent
    if sys.argv[1] == str(own):
        del sys.argv[1]
        _install(own)
    else:
        _start(own)
