"""macOS용 PostgreSQL을 내려받아 `src/automaticdb/_postgres/`에 푼다.

EDB가 내는 실행 파일 묶음을 쓴다. 리눅스용 묶음은 나오지 않으므로 리눅스에서는 PostgreSQL이 내는
패키지를 설치한다.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

VERSION = "18.7-1"
URL = f"https://get.enterprisedb.com/postgresql/postgresql-{VERSION}-osx-binaries.zip"
SHA256 = "402d1542735f2ad562517a30d73a6c3cc5ebbdf46530ecf7a5cdb5cac27f2da4"

TARGET = Path(__file__).parents[1] / "src" / "automaticdb" / "_postgres"

#: 묶음에서 쓰는 것. 관리 화면, 설명서, 헤더는 뺀다.
_FOLDERS = ("bin", "lib", "share")
_LICENSES = ("server_license.txt", "commandlinetools_3rd_party_licenses.txt")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="이미 받아 둔 묶음. 없으면 내려받는다")
    archive: Path | None = parser.parse_args().archive
    if archive is None and sys.platform != "darwin":
        print("macOS용입니다. 리눅스에서는 postgresql-18 패키지를 설치하세요.", file=sys.stderr)
        return 1
    # 다 풀고 확인한 뒤에 제자리로 옮긴다. 도중에 끊겨도 반쯤 푼 것이 남지 않는다.
    with tempfile.TemporaryDirectory(dir=TARGET.parent, prefix="_postgres.") as folder:
        work = Path(folder)
        if archive is None:
            archive = work / "postgresql.zip"
            print(f"내려받는 중입니다(약 460MB): {URL}")
            with urllib.request.urlopen(URL) as answer, archive.open("wb") as file:
                shutil.copyfileobj(answer, file, 1024 * 1024)
        with archive.open("rb") as file:
            found = hashlib.file_digest(file, "sha256").hexdigest()
        if found != SHA256:
            print(f"받은 파일이 알고 있는 것과 다릅니다. sha256: {found}", file=sys.stderr)
            return 1
        unpack(archive, work / "new")
        if sys.platform == "darwin":
            subprocess.run([str(work / "new" / "bin" / "postgres"), "--version"], check=True)
        if TARGET.exists():
            shutil.rmtree(TARGET)
        (work / "new").rename(TARGET)
    print(f"풀었습니다: {TARGET}")
    return 0


def unpack(archive: Path, target: Path) -> None:
    """쓰는 것만, 실행 권한을 살려서 푼다. `zipfile`의 기본 풀기는 실행 권한을 잃는다."""
    with zipfile.ZipFile(archive) as bundle:
        for entry in bundle.infolist():
            parts = PurePosixPath(entry.filename).parts[1:]
            if entry.is_dir() or not parts or ".." in parts:
                continue
            if parts[0] not in _FOLDERS and parts not in [(name,) for name in _LICENSES]:
                continue
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(entry) as source, path.open("wb") as file:
                shutil.copyfileobj(source, file, 1024 * 1024)
            path.chmod(0o755 if (entry.external_attr >> 16) & 0o111 else 0o644)


if __name__ == "__main__":
    raise SystemExit(main())
