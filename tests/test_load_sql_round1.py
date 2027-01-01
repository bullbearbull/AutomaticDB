"""가리키는 행이 없는 것을 거르는 규칙 — 첫 회에 찾은 것."""

from __future__ import annotations

from tests.conftest import Server
from tests.loading import Load

KEY = {"is_key": True}


def test_a_row_pointing_to_a_rejected_row_is_rejected_too(server: Server) -> None:
    # X는 없는 곳을 가리키고, Y는 X를, Z는 Y를 가리킨다. X가 거절되면 Y도, Y가 거절되면 Z도
    # 거절되어야 한다. 한 문장이 적은 오류를 다음 문장에서야 보면 Z가 남아 표에 없는 Y를 가리킨다.
    table = "boss_chain"
    pad = "".join(f"N{n},\n" for n in range(100))
    Load(server, "번호,상사\n" + pad, table, new={"beonho": KEY, "sangsa": {"type": "text"}}).run()
    relation = {"action": "column.relation", "table": table, "column": "sangsa"}
    assert server.ask("/v1/changes", {**relation, "to_table": table})["orphans"] == 0
    more = "".join(f"V{n},\n" for n in range(100))
    load = Load(server, "번호,상사\nX,없는곳\nY,X\nZ,Y\n" + more, table, mode="upsert")
    report = load.run()
    assert report["rejected"] == {"fk_orphan": 3}
    assert report["added"] == 100
    seen = server.ask(f"/v1/loads/{load.batch_id}")["rejected_rows"]
    assert [(row["line"], row["error"], row["column"]) for row in seen] == [
        (2, "fk_orphan", "sangsa"),
        (3, "fk_orphan", "sangsa"),
        (4, "fk_orphan", "sangsa"),
    ]
    found = server.rows(table=table, limit=500)
    assert [row[0] for row in found if row[0] in ("X", "Y", "Z")] == []


def test_a_row_pointing_to_a_row_with_a_missing_parent_is_rejected_at_once(
    server: Server,
) -> None:
    # Y의 상사는 X다. X는 다른 표에 없는 부서를 적어 거절될 행이다. 상사를 보는 컬럼이 부서보다
    # 앞에 있어도, 검사한 결과에 Y가 더해질 행으로 남으면 안 된다.
    owns = "dept_note"
    Load(server, "부서번호,이름\nD1,영업\n", owns, new={"buseobeonho": KEY}).run()
    table = "boss_dept"
    pad = "".join(f"N{n},D1,\n" for n in range(100))
    text = "번호,상사,부서\nA,,D1\nB,A,D1\n" + pad
    Load(
        server,
        text,
        table,
        new={"beonho": KEY, "sangsa": {"type": "text"}, "buseo": {"type": "text"}},
    ).run()
    for column, target in (("sangsa", table), ("buseo", owns)):
        change = {"action": "column.relation", "table": table, "column": column}
        server.ask("/v1/changes", {**change, "to_table": target})
    more = "".join(f"V{n},,D1\n" for n in range(100))
    load = Load(server, "번호,상사,부서\nX,,없는부서\nY,X,D1\n" + more, table, mode="upsert")
    assert load.open()[0] == 200
    status, answer = load.send()
    assert status == 200
    report = answer["data"]["report"]
    assert report["rejected"] == {"fk_orphan": 2}
    assert report["added"] == 100
    assert load.finish()[0] == 200
    found = server.rows(table=table, limit=500)
    assert [row[0] for row in found if row[0] in ("X", "Y")] == []
