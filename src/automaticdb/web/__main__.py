"""웹 프로세스. 관리 프로세스가 켠다."""

from __future__ import annotations

import os
import sys

import uvicorn

from automaticdb.process import stop_when_abandoned


def main() -> None:
    stop_when_abandoned()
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
