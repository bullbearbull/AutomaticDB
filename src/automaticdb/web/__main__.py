"""웹 프로세스. 관리 프로세스가 켠다."""

from __future__ import annotations

import os
import sys

import uvicorn
from uvicorn.supervisors import Multiprocess

from automaticdb.errors import SetupError
from automaticdb.process import open_local, stop_when_abandoned


def main() -> None:
    stop_when_abandoned()
    config = uvicorn.Config(
        "automaticdb.web.app:create_app",
        factory=True,
        workers=int(sys.argv[1]),
        # 앞에 프록시가 없다. 부른 쪽이 스스로 적은 주소를 믿지 않는다.
        proxy_headers=False,
        server_header=False,
        log_level="warning",
        timeout_graceful_shutdown=10,
    )
    try:
        sockets = open_local(int(os.environ["AUTOMATICDB_PORT"]))
    except SetupError as error:
        raise SystemExit(str(error)) from error
    if config.workers > 1:
        Multiprocess(config, sockets=sockets).run()
    else:
        uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    main()
