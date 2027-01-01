"""CSV를 올려 표에 넣기 — 첫 회에 찾은 것."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from tests.conftest import KEEPER, WEB, Server, as_account
from tests.loading import Load

KEY = {"is_key": True}


def test_a_suggested_column_name_avoids_a_hidden_column(server: Server) -> None:
    # 숨긴 컬럼은 표에 그대로 남아 있다. 같은 이름을 권하면 새 컬럼으로 더할 수 없다.
    Load(server, "번호,메모\n1,가\n", "hidden_name", new={"beonho": KEY}).run()
    hidden = as_account(
        server,
        KEEPER,
        "schema_writer",
        "UPDATE catalog.column_entry SET hidden_at = now()"
        " WHERE table_id = (SELECT table_id FROM catalog.table_entry WHERE name = 'hidden_name')"
        " AND name = 'memo'",
    )
    assert hidden.returncode == 0, hidden.stderr
    found = Load(server, "번호,메모\n2,나\n", "hidden_name").inspect()["columns"]
    memo = found[1]
    assert memo["column"] is None
    assert memo["name"] != "memo"
    # 권한 이름으로 새 컬럼을 더할 수 있다.
    added = server.ask(
        "/v1/changes",
        {
            "action": "column.add",
            "table": "hidden_name",
            "new": {
                "name": memo["name"],
                "label": memo["label"],
                "type": "text",
                "sensitivity": "L0",
            },
        },
    )
    assert added["action"] == "column.add"


def test_reading_a_load_does_not_wait_for_a_load_in_progress(server: Server) -> None:
    # 적재를 저장하는 동안에도 그 기록은 잠기지 않고 읽힌다.
    load = Load(server, "번호,값\n1,가\n", "reading_waits", new={"beonho": KEY})
    load.run()
    hold = (
        f"PERFORM 1 FROM load.batch WHERE batch_id = {load.batch_id} FOR UPDATE;"
        " PERFORM pg_sleep(8)"
    )
    with ThreadPoolExecutor() as threads:
        held = threads.submit(as_account, server, WEB, "loader", f"DO $$ BEGIN {hold}; END $$")
        time.sleep(1.0)
        started = time.monotonic()
        status, answer = server.call(f"/v1/loads/{load.batch_id}")
        elapsed = time.monotonic() - started
        assert status == 200, answer
        assert elapsed < 2
        assert held.result().returncode == 0
