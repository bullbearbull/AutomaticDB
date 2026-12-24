"""웹 프로세스. 관리 프로세스가 켠다."""

from __future__ import annotations

import os
import signal
import sys
import threading

import uvicorn


def _stop_when_abandoned() -> None:
    """관리 프로세스가 갑자기 죽으면 표준 입력이 닫힌다. 그때 홀로 남지 않고 끝난다."""
    while os.read(sys.stdin.fileno(), 1):
        pass
    os.kill(os.getpid(), signal.SIGTERM)


def main() -> None:
    threading.Thread(target=_stop_when_abandoned, daemon=True).start()
    uvicorn.run(
        "automaticdb.web.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=int(os.environ["AUTOMATICDB_PORT"]),
        workers=int(sys.argv[1]),
        # 앞에 프록시가 없다. 부른 쪽이 스스로 적은 주소를 믿지 않는다.
        proxy_headers=False,
        server_header=False,
        log_level="warning",
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
