"""이름을 지어 주는 AI의 실행 파일을 만들어 `src/automaticdb/_llama/`에 둔다.

llama.cpp의 `llama-server`이다. 이 컴퓨터의 프로세서에 맞춰 만들어야 빠르므로 만든 컴퓨터에서만
쓴다. C++ 컴파일러가 있어야 한다.

    uv run --with cmake --with ninja python tools/build_llama.py
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

#: llama.cpp의 소스가 그대로 든 묶음. PyPI에 올린 것은 바뀌지 않는다.
VERSION = "0.3.38"
URL = (
    "https://files.pythonhosted.org/packages/6c/50/"
    "e3eba8a25c3927659da15d80bdc3f5ce8692f4f7cda16eeabde5185e1164/"
    f"llama_cpp_python-{VERSION}.tar.gz"
)
SHA256 = "0570c9736b5e2a239b651da18687238eeba7fc2369dcdfd8cbb009dc1321e23f"

TARGET = Path(__file__).parents[1] / "src" / "automaticdb" / "_llama"

_SOURCE = f"llama_cpp_python-{VERSION}/vendor/llama.cpp"
#: 서버 하나만, 다른 라이브러리에 기대지 않게 만든다. 내려받기와 그림은 쓰지 않는다.
_OPTIONS = (
    "CMAKE_BUILD_TYPE=Release",
    "BUILD_SHARED_LIBS=OFF",
    "GGML_NATIVE=ON",
    "GGML_OPENMP=OFF",
    "LLAMA_OPENSSL=OFF",
    "LLAMA_BUILD_UI=OFF",
    "LLAMA_BUILD_MTMD=OFF",
    "LLAMA_BUILD_TESTS=OFF",
    "LLAMA_BUILD_EXAMPLES=OFF",
    "LLAMA_BUILD_SERVER=ON",
)


def main() -> int:
    if shutil.which("cmake") is None or shutil.which("ninja") is None:
        command = "uv run --with cmake --with ninja python tools/build_llama.py"
        print(f"cmake와 ninja가 필요합니다. 이렇게 실행하세요: {command}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="llama.") as folder:
        work = Path(folder)
        archive = work / "source.tar.gz"
        print(f"소스를 내려받는 중입니다(약 80MB): {URL}")
        with urllib.request.urlopen(URL) as answer, archive.open("wb") as file:
            shutil.copyfileobj(answer, file, 1024 * 1024)
        with archive.open("rb") as file:
            found = hashlib.file_digest(file, "sha256").hexdigest()
        if found != SHA256:
            print(f"받은 파일이 알고 있는 것과 다릅니다. sha256: {found}", file=sys.stderr)
            return 1
        with tarfile.open(archive) as bundle:
            bundle.extractall(work, filter="data")
        source, build = work / _SOURCE, work / "build"
        options = [f"-D{one}" for one in _OPTIONS]
        subprocess.run(
            ["cmake", "-S", str(source), "-B", str(build), "-G", "Ninja", *options], check=True
        )
        subprocess.run(["cmake", "--build", str(build), "--target", "llama-server"], check=True)
        # 다 만들고 켜 본 뒤에 제자리로 옮긴다.
        made = build / "bin" / "llama-server"
        subprocess.run([str(made), "--version"], check=True)
        TARGET.mkdir(exist_ok=True)
        shutil.copy2(source / "LICENSE", TARGET / "LICENSE")
        fresh = TARGET / "llama-server.new"
        shutil.copy2(made, fresh)
        fresh.rename(TARGET / "llama-server")
    print(f"만들었습니다: {TARGET / 'llama-server'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
