"""집행 프로세스. 관리 프로세스가 켠다. 웹이 DB에 적어 둔 일감을 하나씩 한다."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from automaticdb.access import limits
from automaticdb.access.job import (
    CHANNEL,
    BeginRegistration,
    ChangeSchema,
    ConfirmChange,
    ConfirmFeeds,
    CreateTable,
    FinishRegistration,
    Job,
    read_job,
)
from automaticdb.access.passkey import Site, local_site
from automaticdb.keeper import change, number_key, registration, schema
from automaticdb.keeper.database import Refusal, connect, has_person
from automaticdb.process import say, stop_when_abandoned

_CLEAN_EVERY_S = 600.0
_RECONNECT_S = 1.0


def main() -> None:
    # 마지막은 확장을 놓는 프로세스의 소켓. 없으면 비어 있다.
    folder, port, keys, order = sys.argv[1:]
    stop_when_abandoned()
    site = local_site(port)
    told = False
    while True:
        try:
            with connect(folder) as conn:
                if not told and not has_person(conn):
                    say(
                        "아직 등록된 관리자가 없습니다. "
                        "다른 터미널에서 `automaticdb setup-code`를 실행하세요."
                    )
                told = True
                number_key.prepare(conn, Path(keys))
                _work(conn, site, Path(keys), order)
        except psycopg.OperationalError:
            # DB가 멈췄다. 관리 프로세스가 다시 켤 때까지 기다린다.
            time.sleep(_RECONNECT_S)


def _work(conn: psycopg.Connection, site: Site, keys: Path, order: str) -> None:
    conn.execute(f"LISTEN {CHANNEL}")
    clean_at = 0.0
    while True:
        if time.monotonic() >= clean_at:
            _clean(conn)
            clean_at = time.monotonic() + _CLEAN_EVERY_S
        while _do_one(conn, site, keys, order):
            pass
        for _ in conn.notifies(timeout=_CLEAN_EVERY_S, stop_after=1):
            pass


def _do_one(conn: psycopg.Connection, site: Site, keys: Path, order: str) -> bool:
    """일감 하나를 한다. 없으면 False."""
    found = conn.execute(
        "SELECT job_id, kind, body FROM access.job"
        " WHERE finished_at IS NULL AND created_at > now() - %s ORDER BY created_at LIMIT 1",
        [limits.JOB_STALE],
    ).fetchone()
    if found is None:
        return False
    job_id, kind, body = found
    try:
        with conn.transaction():
            _finish(conn, job_id, _answer(conn, site, keys, order, kind, body))
    except psycopg.OperationalError:
        raise
    except Exception as error:
        # 오류의 문구에는 받은 값이 섞일 수 있다. 종류만 남긴다.
        say(f"맡은 일을 하지 못했습니다({kind}): {type(error).__qualname__}")
        _finish(conn, job_id, {"failed": True})
    return True


def _answer(
    conn: psycopg.Connection, site: Site, keys: Path, order: str, kind: str, body: Any
) -> dict[str, Any]:
    try:
        return _run(conn, site, keys, order, read_job.validate_python({**body, "kind": kind}))
    except ValidationError:
        return {"refused": "not_readable"}
    except Refusal as refusal:
        return {"refused": refusal.reason, "needed": refusal.needed, "where": refusal.where}


def _run(conn: psycopg.Connection, site: Site, keys: Path, order: str, job: Job) -> dict[str, Any]:
    if isinstance(job, BeginRegistration):
        return registration.begin(conn, site, job)
    if isinstance(job, FinishRegistration):
        return registration.finish(conn, site, job)
    if isinstance(job, ConfirmChange):
        return change.confirm(conn, site, keys, order, job)
    if isinstance(job, CreateTable):
        return schema.create(conn, job)
    if isinstance(job, ChangeSchema):
        return schema.change(conn, job)
    if isinstance(job, ConfirmFeeds):
        return schema.confirm_feeds(conn, job)
    return change.propose(conn, site, job)


def _finish(conn: psycopg.Connection, job_id: Any, result: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE access.job SET finished_at = now(), result = %s WHERE job_id = %s",
        [Jsonb(result), job_id],
    )


def _clean(conn: psycopg.Connection) -> None:
    """쓸 일이 없어진 줄을 지운다."""
    for table in ("login_challenge", "registration", "confirmation", "invitation"):
        conn.execute(f"DELETE FROM access.{table} WHERE expires_at < now()")
    conn.execute("DELETE FROM access.job WHERE created_at < now() - interval '10 minutes'")
    # 확정만 하거나 검사만 하고 넣지 않은 것. 파일은 사람에게 있다.
    conn.execute(
        "DELETE FROM load.batch"
        " WHERE status IN ('open', 'staged') AND created_at < now() - interval '1 day'"
    )
    conn.execute(
        "DELETE FROM access.session WHERE last_used_at < now() - %s OR created_at < now() - %s",
        [limits.SESSION_IDLE, limits.SESSION_LONGEST],
    )
    conn.execute(
        "DELETE FROM access.login_failure WHERE last_at < now() - %s", [limits.LOGIN_BLOCK]
    )


if __name__ == "__main__":
    main()
