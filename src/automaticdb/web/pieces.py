"""프로그램이 보낸 조각 하나를 검사하고 표에 넣는다.

조각마다 트랜잭션 하나다. 처음 온 자료와 모양이 바뀐 자료는 사람이 확정할 때까지 넣지 않는다.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypeVar

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from automaticdb.loading.announcement import AnnouncedTable, Announcement
from automaticdb.loading.csv_file import MOST_COLUMNS
from automaticdb.loading.lines import (
    NumbersSeen,
    Rows,
    UnreadableLines,
    prepare_lines,
    scan_rows,
)
from automaticdb.loading.plan import Mode
from automaticdb.loading.rows import Target
from automaticdb.loading.scan import Seen, merge
from automaticdb.say import Say
from automaticdb.web.caller import Token, out_of_scope
from automaticdb.web.envelope import ApiError
from automaticdb.web.group_sql import GroupSql
from automaticdb.web.load_sql import Column, LoadSql, Table, hidden_columns, read_table
from automaticdb.web.staging import (
    GONE_SHARE,
    WRONG_SHARE,
    as_checked,
    busy,
    conflict,
    drop_repeats,
    hold_run,
    hold_table,
    invalid,
    make_seal,
    put,
    read_counts,
    seals,
    set_aside,
    stage,
)

_Made = TypeVar("_Made")

Stop = Literal[
    "numbers_found",
    "too_many_wrong",
    "too_many_superseded",
    "too_many_deleted",
    "missing_columns",
    "wrong_and_deleted",
    "group_split",
]

#: 사람이 봐야 하는 새 자료를 이만큼까지 받는다. 이름만 바꿔 가며 화면을 채우지 못하게 한다.
_MOST_UNCONFIRMED = 200
#: 컬럼 하나에 적어 두는 개인정보의 종류.
_MOST_PII = 20
#: 시계가 조금 어긋난 것은 봐준다. 먼 앞날의 것을 받으면 그 뒤로 온 것이 모두 옛것이 된다.
_CLOCK_SLACK = timedelta(days=1)
#: 묶음이 작으면 몇 행만 줄어도 비율이 크다. 이만큼까지는 묻지 않는다.
_FEW_GONE = 100
#: 행을 읽기만 하는 동안 이만큼마다 DB에 말을 건다. 말이 없으면 1분 뒤에 연결이 끊긴다.
_KEEP_AWAKE = 15.0

#: 답에 싣는 센 수.
_COUNTS = (
    "rows_read",
    "row_count",
    "added",
    "changed",
    "unchanged",
    "deleted",
    "kept_newer",
    "rejected",
    "quarantined",
    "superseded",
    "same_twice",
    "missing_columns",
)


@dataclass(frozen=True)
class Sender:
    """넣기 전용 토큰과, 그 토큰이 부를 수 있는 표의 이름."""

    token: Token
    targets: frozenset[str]

    def check(self, target: str, where: str = "tables[0].target_table") -> None:
        if target not in self.targets:
            raise out_of_scope(
                Say("이 토큰으로 보낼 수 없는 표입니다.", "This token can't send to this table."),
                Say(
                    "토큰을 발급할 때 target_table의 이름을 입력했는지 확인하세요.",
                    "Check that the target_table name was entered when the token was issued.",
                ),
                where,
            )


@dataclass(frozen=True)
class _Feed:
    """되풀이해 오는 자료와 사람이 확정한 것."""

    feed_id: int
    #: 확정하지 않았거나 지운 표이면 표의 번호와 이름이 None.
    table_id: int | None
    table: str | None
    mode: Mode | None
    #: 통째로 바꿀 때 묶음을 가르는 컬럼. 보내는 쪽이 부르는 이름이다.
    group_by: frozenset[str]
    #: 새로 낼 때마다 달라져, 없어지는 행을 셀 때 보지 않는 컬럼. 보내는 쪽이 부르는 이름이다.
    renewed: frozenset[str]
    #: 보내는 쪽이 부르는 이름마다 넣을 컬럼의 번호. 넣지 않기로 했으면 None.
    columns: dict[str, int | None]
    #: 확정할 때 보내는 쪽이 알린 방법. 사람이 고른 것과 다를 수 있다.
    sent_mode: str | None
    confirmed_at: str | None
    #: 사람에게 물어 둔 것. 확정한 것이 같은지 볼 때는 보지 않는다.
    proposal: dict[str, Any] | None = field(compare=False)

    def name_of(self, column: Column) -> str:
        """보내는 쪽이 부르는 이름."""
        return next((k for k, v in self.columns.items() if v == column.column_id), column.name)


@dataclass
class _Fit:
    """받은 컬럼을 확정한 표에 맞춘 것."""

    filled: list[Column] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)
    #: 확정할 때는 있었는데 이번에 오지 않은 컬럼. 보내는 쪽이 부르는 이름이다.
    missing: list[str] = field(default_factory=list)
    #: 묶음을 가르는 컬럼.
    group_by: list[Column] = field(default_factory=list)
    #: 넣을 수 없는 까닭과 그 컬럼.
    reasons: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)


async def take(
    conn: psycopg.AsyncConnection, sender: Sender, told: Announcement, rows: Rows
) -> dict[str, Any]:
    """알림과 행을 함께 받아 넣는다. 번호가 같은 조각은 한 번만 넣는다."""
    _check(sender, told)
    async with conn.transaction():
        before, answer = await _look_up(conn, sender, told)
        return answer or await _work(conn, sender, told, rows, before)


async def announce(
    conn: psycopg.AsyncConnection, sender: Sender, told: Announcement
) -> dict[str, Any]:
    """행을 나눠 보낼 조각을 알린다. 넣을 수 없는 것이면 행을 받기 전에 답한다."""
    _check(sender, told)
    async with conn.transaction():
        before, answer = await _look_up(conn, sender, told)
        if answer is not None:
            return answer
        if not told.table.row_count:
            return await _take_empty(conn, sender, told, Rows([]), before)
        feed = await _find_feed(conn, told) or await _enter_feed(conn, sender, told)
        table = await read_table(conn, feed.table) if feed.table else None
        fit = _fit(feed, table, told.table)
        if fit.reasons:
            return await _ask(conn, feed, told, fit, before)
        batch_id = await _claim(conn, sender, told, feed, before)
        await conn.execute(
            # 다시 알렸으면 그때부터 하루를 기다린다.
            "UPDATE load.batch SET status = 'open', plan = %s, report = '{}', created_at = now()"
            " WHERE batch_id = %s",
            [Jsonb(told.model_dump(mode="json")), batch_id],
        )
        return await answer_for(conn, sender, await read_piece(conn, sender, batch_id))


async def finish(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    batch: dict[str, Any],
    rows: Rows,
) -> dict[str, Any]:
    """나눠 보낸 조각을 넣는다. `batch`는 이 트랜잭션에서 잠그고 읽은 것이다."""
    told = Announcement.model_validate_json(batch["plan"])
    return await _work(conn, sender, told, rows, batch)


async def read_piece(
    conn: psycopg.AsyncConnection, sender: Sender, batch_id: int, *, lock: bool = False
) -> dict[str, Any]:
    cursor = await conn.cursor(row_factory=dict_row).execute(
        sql.SQL(
            """
            SELECT b.batch_id, b.service, b.run_id, b.piece_no, b.status, b.report, b.accepted,
                   b.feed_id, b.announced, b.plan::text AS plan
            FROM load.batch b JOIN load.feed f USING (feed_id)
            WHERE b.batch_id = %s AND f.target = ANY (%s) {}
            """
        ).format(sql.SQL("FOR UPDATE OF b" if lock else "")),
        [batch_id, list(sender.targets)],
    )
    batch = await cursor.fetchone()
    if batch is None:
        raise ApiError(
            "not_found",
            Say("전송을 찾을 수 없습니다.", "Piece not found."),
            where="batch_id",
            what_to_do=Say(
                "시작한 뒤 하루 안에 완료하지 않은 전송은 지워집니다. 처음부터 다시 보내세요.",
                "Pieces that aren't finished within a day are removed. Start over from the "
                "announcement.",
            ),
            retry="after_fix",
        )
    return batch


async def answer_for(
    conn: psycopg.AsyncConnection, sender: Sender, batch: dict[str, Any]
) -> dict[str, Any]:
    """적어 둔 조각의 답."""
    answer = _answer(batch, batch["batch_id"], batch["status"], batch["report"])
    report = batch["report"]
    if batch["status"] == "waiting" and report.get("stops") == ["numbers_found"]:
        # 그사이 답한 컬럼은 다시 묻지 않는다. 가운데 답한 것이 있으면 그것만 빼고 알린다.
        cursor = await conn.execute(
            f"SELECT {UNANSWERED} FROM load.batch b JOIN load.feed f USING (feed_id)"
            " WHERE b.batch_id = %s",
            [batch["batch_id"]],
        )
        row = await cursor.fetchone()
        left = set(row[0] or []) if row else set()
        answer["columns"] = [name for name in report.get("columns", []) if name in left]
    if batch["status"] == "open":
        cursor = await conn.execute(
            # 다른 토큰으로 보낸 것은 열 수 없으니 받지 않은 것으로 알린다.
            "SELECT part_no FROM load.part WHERE batch_id = %s AND token_id = %s ORDER BY part_no",
            [batch["batch_id"], sender.token.token_id],
        )
        answer["received_parts"] = [row[0] for row in await cursor.fetchall()]
    return answer


def _answer(
    piece: dict[str, Any], batch_id: int | None, state: str, report: dict[str, Any] | None = None
) -> dict[str, Any]:
    asked = report if report and state == "waiting" else {"stops": [], "columns": []}
    # 넣지 않은 조각을 넣으면 무엇이 달라지는지는 화면에서만 본다.
    done = report if report and state in ("loaded", "rolled_back") else None
    return {
        "run_id": piece["run_id"],
        "piece_no": piece["piece_no"],
        "batch_id": batch_id,
        "state": state,
        "reasons": asked["stops"],
        "columns": asked["columns"],
        "report": {name: done[name] for name in _COUNTS} if done else None,
    }


def _named(told: Announcement) -> dict[str, Any]:
    return {"run_id": told.source.run_id, "piece_no": told.source.piece_no}


def _check(sender: Sender, told: Announcement) -> None:
    sender.check(told.table.target_table)
    if told.source.collected_at > datetime.now(UTC) + _CLOCK_SLACK:
        raise invalid(
            Say("수집 시각이 미래입니다.", "The collection time is in the future."),
            Say(
                "보내는 컴퓨터와 서버의 시계를 확인하세요.",
                "Check the clocks on the sending computer and the server.",
            ),
            "source.collected_at",
        )
    if told.table.mode == "replace" and not told.table.upsert_keys:
        raise invalid(
            Say(
                "교체할 그룹을 나누는 컬럼이 없습니다.",
                "No columns were given to group the rows to replace.",
            ),
            Say(
                "upsert_keys에 그룹을 나누는 컬럼을 적으세요. 그 값이 같은 행을 모두 교체합니다.",
                "List the grouping columns in upsert_keys. All rows with the same values are "
                "replaced.",
            ),
            "tables[0].upsert_keys",
        )
    if told.table.mode == "replace" and told.table.primary_key:
        raise invalid(
            Say(
                "행마다 키가 있는 데이터는 그룹별로 교체하지 않습니다.",
                "Data with a key for each row isn't replaced by group.",
            ),
            Say(
                "primary_key를 []로 보내거나, increment_mode를 upsert로 보내세요.",
                "Send primary_key as [] or increment_mode as upsert.",
            ),
            "tables[0].primary_key",
        )


async def _look_up(
    conn: psycopg.AsyncConnection, sender: Sender, told: Announcement
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """전에 받은 조각과, 이제 할 일이 없으면 그 답."""
    undone = await hold_run(conn, told.source.service, told.source.run_id)
    before = await _find(conn, told)
    if before is not None:
        return before, await _known(conn, sender, told, before)
    return None, _answer(_named(told), None, "rolled_back") if undone else None


async def _find(conn: psycopg.AsyncConnection, told: Announcement) -> dict[str, Any] | None:
    cursor = await conn.cursor(row_factory=dict_row).execute(
        """
        SELECT batch_id, run_id, piece_no, status, report, accepted, feed_id, announced
        FROM load.batch WHERE service = %s AND run_id = %s AND piece_no = %s FOR UPDATE
        """,
        [told.source.service, told.source.run_id, told.source.piece_no],
    )
    return await cursor.fetchone()


async def _known(
    conn: psycopg.AsyncConnection, sender: Sender, told: Announcement, before: dict[str, Any]
) -> dict[str, Any] | None:
    """전에 받은 조각의 답. 이제 넣을 수 있는 것이면 None."""
    if before["announced"] != told.digest():
        raise conflict(
            Say(
                "같은 번호로 다른 내용을 이미 받았습니다.",
                "Different content was already received under the same number.",
            ),
            Say(
                "새로 수집한 데이터라면 run_id를 새로 만들어 보내세요.",
                "If this is a new collection, send it with a new run_id.",
            ),
            "source.piece_no",
        )
    if before["status"] == "open" or (
        before["status"] == "waiting" and await _answered(conn, before)
    ):
        return None
    return await answer_for(conn, sender, before)


#: 번호의 모양이 나왔고, 어떻게 할지 아직 답하지 않은 컬럼. `b`는 조각이고 `f`는 그 자료다.
_ASKED = """
    SELECT one.key FROM jsonb_each_text(f.columns) one
    JOIN catalog.column_entry e ON e.column_id = one.value::bigint
    WHERE b.report -> 'stops' ? 'numbers_found' AND b.report -> 'columns' ? one.key
      AND e.replacement IS NULL AND e.hidden_at IS NULL
"""
UNANSWERED = f"ARRAY({_ASKED} ORDER BY e.position)"
#: 그 가운데 번호를 가릴 수 없는 컬럼. 글자가 아니거나, 행을 찾거나 잇는 데에 쓴다.
NOT_SEALABLE = f"""
    ARRAY({_ASKED}
          AND (e.is_key OR e.number_system IS NOT NULL
               OR EXISTS (SELECT 1 FROM catalog.relation r
                          WHERE e.column_id IN (r.from_column, r.to_column))
               OR NOT EXISTS (SELECT 1 FROM pg_attribute a JOIN catalog.table_entry t
                                  ON a.attrelid = to_regclass('business.' || t.name)
                              WHERE t.table_id = e.table_id AND a.attname = e.name
                                AND a.atttypid = 'text'::regtype))
          ORDER BY e.position)
"""

#: 조각이 멈춘 뒤에 넣을 곳을 다시 정했는가. 앞의 결과와, 그것을 보고 한 답은 이제 맞지 않는다.
MOVED = """
    (b.report ? 'confirmed_at'
     AND (b.report ->> 'confirmed_at')::timestamptz IS DISTINCT FROM f.confirmed_at)
"""
#: 멈춘 까닭에 사람이 답해, 다시 보내면 이어서 검사하는가.
ANSWERED = f"""
    (b.accepted IS NOT NULL OR {MOVED}
     OR (b.report -> 'stops' = '["numbers_found"]' AND cardinality({UNANSWERED}) = 0))
"""


async def _answered(conn: psycopg.AsyncConnection, before: dict[str, Any]) -> bool:
    cursor = await conn.execute(
        f"SELECT {ANSWERED} FROM load.batch b JOIN load.feed f USING (feed_id)"
        " WHERE b.batch_id = %s",
        [before["batch_id"]],
    )
    row = await cursor.fetchone()
    return bool(row and row[0])


async def _find_feed(conn: psycopg.AsyncConnection, told: Announcement) -> _Feed | None:
    """이 조각이 속한 자료. 처음 온 것이면 None."""
    cursor = await conn.execute(
        """
        SELECT f.feed_id, t.table_id, t.name, f.mode, f.group_by, f.renewed, f.columns,
               f.sent ->> 'mode', f.confirmed_at, f.proposal
        FROM load.feed f LEFT JOIN catalog.table_entry t USING (table_id)
        WHERE f.service = %s AND f.dataset = %s AND f.target = %s
        """,
        [told.source.service, told.source.dataset, told.table.target_table],
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    feed_id, table_id, table, mode, group_by, renewed, columns, sent, confirmed_at, proposal = row
    return _Feed(
        feed_id,
        table_id,
        table,
        mode,
        frozenset(group_by),
        frozenset(renewed),
        columns,
        sent,
        _as_text(confirmed_at),
        proposal,
    )


def _as_text(moment: datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat() if moment else None


async def _enter_feed(conn: psycopg.AsyncConnection, sender: Sender, told: Announcement) -> _Feed:
    """처음 온 자료를 적어 둔다."""
    await conn.execute(
        """
        INSERT INTO load.feed (service, dataset, target, account_id)
        SELECT %s, %s, %s, %s
        WHERE (SELECT count(*) FROM load.feed f
               WHERE f.table_id IS NULL
                 AND (f.proposal IS NOT NULL
                      OR EXISTS (SELECT 1 FROM load.batch b
                                 WHERE b.feed_id = f.feed_id AND b.status = 'waiting'))) < %s
        ON CONFLICT DO NOTHING
        """,
        [
            told.source.service,
            told.source.dataset,
            told.table.target_table,
            sender.token.account_id,
            _MOST_UNCONFIRMED,
        ],
    )
    feed = await _find_feed(conn, told)
    if feed is None:
        raise conflict(
            Say(
                "저장 설정을 기다리는 데이터가 너무 많아 새 데이터를 받지 않습니다.",
                "Too many datasets are waiting for setup, so new ones aren't accepted.",
            ),
            Say(
                "화면의 '프로그램 연동'에서 기다리는 데이터를 먼저 설정하거나 무시하세요.",
                "Set up or dismiss the waiting ones in Feeds on the screen first.",
            ),
            "source.dataset",
        )
    return feed


def _fit(feed: _Feed, table: Table | None, told: AnnouncedTable) -> _Fit:
    """받은 컬럼을 사람이 확정한 표에 맞춘다."""
    if feed.table is None:
        return _Fit(reasons=["new_table"])
    if table is None:
        return _Fit(reasons=["table_not_available"])
    fit = _Fit()
    names = [column.target_column for column in told.columns]
    new = [name for name in names if name not in feed.columns]
    by_id = {c.column_id: c for c in table.columns if not c.generated}
    for index, name in enumerate(names):
        column = by_id.get(feed.columns.get(name) or 0)
        # 넣지 않기로 했거나 숨긴 컬럼은 버린다.
        if column is not None:
            if name in feed.group_by:
                fit.group_by.append(column)
            fit.filled.append(column)
            fit.targets.append(
                Target(
                    index,
                    name,
                    column.name,
                    column.type,
                    column.is_key,
                    column.required,
                    column.replacement,
                )
            )
    fit.missing = [
        name
        for name, column_id in feed.columns.items()
        if column_id in by_id and by_id[column_id] not in fit.filled
    ]
    needed = [feed.name_of(c) for c in by_id.values() if c.required and c not in fit.filled]
    if new:
        fit.reasons.append("new_columns")
    elif not fit.filled:
        # 넣기로 한 것이 하나도 오지 않았다.
        needed = needed or fit.missing
    if needed or not (new or fit.filled):
        fit.reasons.append("missing_required")
    fit.columns = new + needed
    if feed.mode == "replace":
        _check_groups(feed, told, fit)
    elif told.mode == "replace" and feed.sent_mode != "replace":
        # 사람이 정한 뒤에 통째로 바꾸는 자료가 되었다. 하던 대로 더하면 같은 행이 겹친다.
        fit.reasons.append("mode_changed")
    # 새 컬럼이 바뀐 열쇠와 겹치면 양쪽에서 한 번씩 적힌다. 차례는 두고 한 번만 남긴다.
    fit.columns = list(dict.fromkeys(fit.columns))
    return fit


def _check_groups(feed: _Feed, told: AnnouncedTable, fit: _Fit) -> None:
    """확정한 대로 묶음을 바꿔도 되는가. 어긋나면 남아야 할 행까지 지운다."""
    if told.mode != "replace":
        # 바뀐 행만 보내는 것이면 나머지 행이 지워진다.
        fit.reasons.append("mode_changed")
    elif set(told.upsert_keys) != feed.group_by:
        fit.reasons.append("keys_changed")
        fit.columns += sorted(feed.group_by.symmetric_difference(told.upsert_keys))
    elif len(fit.group_by) < len(feed.group_by) or any(
        column.type != "text" or seals(column) for column in fit.group_by
    ):
        fit.reasons.append("keys_changed")
        fit.columns += sorted(feed.group_by)


async def _ask(
    conn: psycopg.AsyncConnection,
    feed: _Feed,
    told: Announcement,
    fit: _Fit,
    before: dict[str, Any] | None,
    seen: Mapping[str, Seen] | None = None,
) -> dict[str, Any]:
    """받은 모양을 화면에 올린다. 행은 저장하지 않는다."""
    cursor = await conn.execute(
        "SELECT proposal, confirmed_at FROM load.feed WHERE feed_id = %s FOR UPDATE",
        [feed.feed_id],
    )
    row = await cursor.fetchone()
    if row is None or _as_text(row[1]) != feed.confirmed_at:
        # 행을 읽는 사이에 사람이 확정했다. 이미 답한 것을 다시 묻지 않는다.
        raise busy()
    shown = row[0]
    seen = seen or {}
    columns = _merge(shown["columns"] if shown else [], told.table, seen)
    # 앞선 판이 물어 둔 것에는 없다.
    found = set(shown.get("numbers", []) if shown else [])
    found |= {name for name, one in seen.items() if one["number"]}
    wanted = {
        "reasons": fit.reasons,
        "missing": [name for name in fit.columns if name in feed.columns],
        "mode": told.table.mode,
        "keys": list(told.table.keys),
        "columns": columns,
        "numbers": [column["name"] for column in columns if column["name"] in found],
    }
    if wanted != shown:
        await conn.execute(
            "UPDATE load.feed SET proposal = %s, proposed_at = now() WHERE feed_id = %s",
            [Jsonb(wanted), feed.feed_id],
        )
    asked = {"stops": fit.reasons, "columns": fit.columns}
    return _answer(_named(told), before["batch_id"] if before else None, "waiting", asked)


def _merge(
    shown: list[dict[str, Any]], told: AnnouncedTable, seen: Mapping[str, Seen]
) -> list[dict[str, Any]]:
    """컬럼은 조각마다 다를 수 있다. 지금까지 온 것을 모두 모아 한 번에 묻는다."""
    columns = {column["name"]: column for column in shown}
    now = {}
    for column in told.columns:
        name = column.target_column
        before = columns.get(name)
        was = before or {"sensitivity": None, "pii_types": []}
        levels = [one for one in (was["sensitivity"], column.sensitivity) if one]
        now[name] = {
            "name": name,
            "source": column.source_column,
            "type": column.kind,
            "required": not column.nullable,
            # 한 번이라도 개인정보라고 적었으면, 다음 조각에 적지 않아도 남긴다.
            "sensitivity": max(levels, default=None),
            "pii_types": list(dict.fromkeys([*was["pii_types"], *column.pii_types]))[:_MOST_PII],
            "seen": merge(was.get("seen"), seen.get(name), is_first=before is None),
        }
    columns |= now
    return list(columns.values() if len(columns) <= MOST_COLUMNS else now.values())


async def _claim(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    told: Announcement,
    feed: _Feed,
    before: dict[str, Any] | None,
) -> int:
    """이 조각을 대장에 적는다."""
    if before is not None:
        return int(before["batch_id"])
    piece = told.source
    cursor = await conn.execute(
        """
        INSERT INTO load.batch
            (account_id, token_id, feed_id, table_name, mode, source_name, source_sha256,
             service, run_id, piece_no, slice, collected_at, announced, anchor)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (service, run_id, piece_no) DO NOTHING RETURNING batch_id
        """,
        [
            sender.token.account_id,
            sender.token.token_id,
            feed.feed_id,
            feed.table or told.table.target_table,
            feed.mode or told.table.mode,
            piece.dataset,
            bytes.fromhex(piece.content_sha256),
            piece.service,
            piece.run_id,
            piece.piece_no,
            piece.slice,
            piece.collected_at,
            told.digest(),
            Jsonb(piece.anchor.model_dump(mode="json")) if piece.anchor else None,
        ],
    )
    row = await cursor.fetchone()
    if row is None:
        # 같은 조각이 방금 다른 연결로 들어왔다. 다시 보내면 그 답을 받는다.
        raise busy()
    return int(row[0])


async def _take_empty(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    told: Announcement,
    rows: Rows,
    before: dict[str, Any] | None,
) -> dict[str, Any]:
    """행이 없는 조각. 넣을 것은 없어도, 보내는 쪽이 빼고 보낸 행이 많으면 사람이 본다."""
    await _read_all(rows, told)
    report = _judge(_count_nothing(told))
    state = "loaded" if _accepted(report, before) else "waiting"
    feed = await _find_feed(conn, told)
    if feed is None:
        if state == "loaded":
            # 처음 보는 자료인데 볼 것도 없다. 적어 두지 않는다.
            return _answer(_named(told), None, state, report)
        feed = await _enter_feed(conn, sender, told)
    batch_id = await _claim(conn, sender, told, feed, before)
    return await _settle(conn, told, batch_id, state, report)


async def _work(
    conn: psycopg.AsyncConnection,
    sender: Sender,
    told: Announcement,
    rows: Rows,
    before: dict[str, Any] | None,
) -> dict[str, Any]:
    """행을 검사하고, 멈출 까닭이 없으면 넣는다."""
    if not told.table.row_count:
        return await _take_empty(conn, sender, told, rows, before)
    feed = await _find_feed(conn, told) or await _enter_feed(conn, sender, told)
    mode: Mode = feed.mode or told.table.mode
    table = await read_table(conn, feed.table) if feed.table else None
    fit = _fit(feed, table, told.table)
    if table is None or fit.reasons:
        # 넣지 못해도 행은 왔다. 번호를 어떻게 할지도 함께 물어, 확정한 뒤에 또 멈추지 않게 한다.
        seen = await _look_over(conn, rows, told, feed, fit)
        return await _ask(conn, feed, told, fit, before, seen)
    if feed.proposal is not None and _is_settled(feed):
        # 물었던 것이 저절로 풀렸다.
        await conn.execute(
            "UPDATE load.feed SET proposal = NULL, proposed_at = NULL WHERE feed_id = %s",
            [feed.feed_id],
        )
    batch_id = await _claim(conn, sender, told, feed, before)
    numbers = await _stage(conn, batch_id, told, fit, rows)
    if numbers:
        report = _count_nothing(told) | {
            "stops": ["numbers_found"],
            "columns": numbers,
            "confirmed_at": feed.confirmed_at,
        }
        return await _settle(conn, told, batch_id, "waiting", report)

    held = await hold_table(conn, table.name)
    if held is None or held.table_id != feed.table_id or await _find_feed(conn, told) != feed:
        # 검사하는 사이에 사람이 자료를 넣을 곳을 바꿨거나 표를 숨겼다.
        raise busy()
    fresh = _fit(feed, held, told.table)
    if fresh.reasons or as_checked(fresh.filled) != as_checked(fit.filled):
        # 검사하는 사이에 컬럼의 설정이 바뀌었다.
        raise busy()
    if mode == "replace":
        groups = GroupSql(held, fresh.filled, batch_id, fresh.group_by)
        steps: LoadSql = groups
        report = await _examine_groups(conn, batch_id, groups, held, feed, fresh, told)
    else:
        newer = await _find_newer(conn, held, told) if mode == "upsert" else None
        steps = LoadSql(held, fresh.filled, batch_id, newer)
        report = await _examine(conn, batch_id, steps, fresh, mode, told)
    report["confirmed_at"] = feed.confirmed_at
    if not _accepted(report, before):
        return await _settle(conn, told, batch_id, "waiting", report)
    await put(conn, steps, mode, fresh.filled, fed=True)
    await conn.execute(
        "UPDATE load.batch SET table_id = %s, table_name = %s, mode = %s, group_by = %s"
        " WHERE batch_id = %s",
        [
            held.table_id,
            held.name,
            mode,
            steps.group_ids if isinstance(steps, GroupSql) else None,
            batch_id,
        ],
    )
    return await _settle(conn, told, batch_id, "loaded", report)


def _is_settled(feed: _Feed) -> bool:
    """넣을 수 있는 조각이 온 지금, 앞에 물어 둔 것에 더 답할 것이 없는가."""
    asked = feed.proposal
    # 처음 보는 컬럼은 다른 조각에만 있을 수 있다.
    return (
        asked is None
        or "new_columns" not in asked["reasons"]
        or all(column["name"] in feed.columns for column in asked["columns"])
    )


async def _look_over(
    conn: psycopg.AsyncConnection, rows: Rows, told: Announcement, feed: _Feed, fit: _Fit
) -> dict[str, Seen]:
    """사람이 답하지 않은 컬럼을 훑어, 무엇을 권할지와 신분 번호의 모양이 있는지 본다."""
    # 표가 있으면, 답한 컬럼과 넣지 않기로 한 컬럼과 숨긴 컬럼은 묻지 않는다.
    # 새 표이거나 표를 지금 쓸 수 없을 때만 정해 둔 것 없이 모두 본다.
    blind = bool({"new_table", "table_not_available"} & set(fit.reasons))
    settled = set(feed.columns) if fit.targets or not blind else set()
    settled -= {target.title for target in fit.targets if target.replacement is None}
    asked = {
        index: column.target_column
        for index, column in enumerate(told.table.columns)
        if column.target_column not in settled
    }
    try:
        scans = await while_awake(conn, scan_rows, rows, len(told.table.columns), asked)
    except UnreadableLines as error:
        raise unreadable_rows(error) from error
    _verify(rows, told)
    titles = {column.target_column: column.source_column for column in told.table.columns}
    return {name: scan.result(f"{name} {titles[name]}") for name, scan in scans.items()}


async def while_awake(
    conn: psycopg.AsyncConnection, work: Callable[..., _Made], *given: Any
) -> _Made:
    """DB를 쓰지 않는 긴 일을 하는 동안, 열어 둔 트랜잭션이 끊기지 않게 한다."""
    working = asyncio.create_task(asyncio.to_thread(work, *given))
    try:
        while not (await asyncio.wait({working}, timeout=_KEEP_AWAKE))[0]:
            await conn.execute("SELECT 1")
        return await working
    finally:
        working.cancel()


async def _read_all(rows: Rows, told: Announcement) -> None:
    try:
        await asyncio.to_thread(rows.skip)
    except UnreadableLines as error:
        raise unreadable_rows(error) from error
    _verify(rows, told)


async def _stage(
    conn: psycopg.AsyncConnection, batch_id: int, told: Announcement, fit: _Fit, rows: Rows
) -> list[str]:
    """행을 대기 표에 넣는다. 신분 번호의 모양이 든 컬럼이 있으면 그 이름을 돌려준다."""
    seal = await make_seal(conn, batch_id, fit.filled)
    numbers: list[str] = []
    try:
        # 번호를 찾으면 넣던 것을 되돌리고, 찾았다는 것만 적는다.
        async with conn.transaction():
            width = len(told.table.columns)
            await stage(conn, batch_id, prepare_lines(rows, width, fit.targets, seal))
    except NumbersSeen as seen:
        numbers = seen.columns
    except UnreadableLines as error:
        raise unreadable_rows(error) from error
    _verify(rows, told)
    return numbers


def unreadable_rows(error: UnreadableLines) -> ApiError:
    return ApiError(
        "too_large" if error.too_large else "invalid_request",
        error.message,
        where="rows",
        what_to_do=error.what_to_do,
        retry="after_fix",
    )


def _verify(rows: Rows, told: Announcement) -> None:
    if rows.count != told.table.row_count:
        raise invalid(
            Say(
                "알린 행 수와 받은 행 수가 다릅니다.",
                "The number of rows received doesn't match the number announced.",
            ),
            Say("처음부터 다시 만들어 보내세요.", "Build it again from the start and resend it."),
            "tables[0].row_count",
        )
    if rows.sha256 != told.source.content_sha256:
        raise invalid(
            Say(
                "알린 해시와 받은 행의 해시가 다릅니다.", "The rows don't match the announced hash."
            ),
            Say(
                "압축하기 전의 줄을 줄바꿈까지 이어 붙여 SHA-256을 계산한 뒤 다시 보내세요.",
                "Compute the SHA-256 over the uncompressed lines, line breaks included, and "
                "resend it.",
            ),
            "source.content_sha256",
        )


async def _find_newer(conn: psycopg.AsyncConnection, table: Table, told: Announcement) -> list[int]:
    """이 조각을 수집한 뒤에 수집했거나, 사람이 파일로 넣은 묶음."""
    cursor = await conn.execute(
        "SELECT batch_id FROM load.batch WHERE table_id = %s AND status = 'loaded'"
        " AND coalesce(collected_at, loaded_at) > %s",
        [table.table_id, told.source.collected_at],
    )
    return [row[0] for row in await cursor.fetchall()]


def _count_nothing(told: Announcement) -> dict[str, Any]:
    """넣지 않은 조각의 결과."""
    table = told.table
    return {
        "rows_read": table.rows_read,
        "row_count": table.row_count,
        "added": 0,
        "changed": 0,
        "unchanged": 0,
        "deleted": 0,
        "kept_newer": 0,
        "rejected": {},
        "quarantined": table.quarantined.count,
        "superseded": table.superseded,
        "same_twice": 0,
        "missing_columns": [],
        "left_out": table.quarantined.count + table.superseded,
        "vanished": 0,
        "losing": {},
        "stops": [],
        "columns": [],
    }


async def _examine(
    conn: psycopg.AsyncConnection,
    batch_id: int,
    steps: LoadSql,
    fit: _Fit,
    mode: Mode,
    told: Announcement,
) -> dict[str, Any]:
    """틀린 행을 빼고, 넣으면 무엇이 달라지는지 센다."""
    report = _count_nothing(told)
    keyed = any(c.is_key for c in fit.filled)
    for statement in steps.orphans():
        await conn.execute(statement)
    if keyed:
        report["same_twice"] = await drop_repeats(conn, steps, mode)
    rejected = await set_aside(conn, batch_id)
    report["superseded"] += rejected.pop("superseded", 0)
    report["rejected"] = rejected
    report["added"], report["changed"], same = await read_counts(conn, steps.compare())
    if keyed and mode == "upsert":
        (report["kept_newer"],) = await read_counts(conn, steps.count_kept())
    report["unchanged"] = same - report["kept_newer"]
    report["missing_columns"] = fit.missing
    return _judge(report)


async def _examine_groups(
    conn: psycopg.AsyncConnection,
    batch_id: int,
    steps: GroupSql,
    table: Table,
    feed: _Feed,
    fit: _Fit,
    told: Announcement,
) -> dict[str, Any]:
    """바꿀 묶음을 정하고, 넣으면 무엇이 지워지는지 센다."""
    report = _count_nothing(told)
    for statement in steps.orphans():
        await conn.execute(statement)
    report["rejected"] = await set_aside(conn, batch_id)
    await conn.execute(steps.note_groups())
    newer = await _find_newer(conn, table, told)
    if newer:
        (unlike,) = await read_counts(conn, steps.count_unlike(newer))
        mark, leave = steps.keep_all() if unlike else steps.keep_newer(newer)
        await conn.execute(mark)
        report["kept_newer"] = (await conn.execute(leave)).rowcount
    await conn.execute(steps.pair_same())
    report["added"], _, report["unchanged"] = await read_counts(conn, steps.compare())
    report["deleted"], there, thinned = await read_counts(
        conn, steps.count_deleted(GONE_SHARE, _FEW_GONE)
    )
    report["missing_columns"] = fit.missing
    report = _judge(report)
    if not report["deleted"]:
        return report

    stops = report["stops"]
    chosen = {feed.columns.get(name) for name in feed.renewed}
    renewed = [c for c in table.columns if c.column_id in chosen]
    # 묶음을 여럿 보냈으면 하나가 거의 비어도 모두 합친 비율은 작다.
    if thinned or report["deleted"] > max(there * GONE_SHARE, _FEW_GONE):
        found = await _look_for_vanished(conn, steps, table, renewed, there)
        if found is not None:
            stops.append("too_many_deleted")
            guess, report["vanished"] = found
            report["renewed"] = [feed.name_of(c) for c in guess]
    absent = [c for c in table.columns if not c.generated and c not in fit.filled]
    # 원본이 더는 주지 않는 컬럼을 빈 값으로 채워 보내는 프로그램이 있다.
    asked = [c for c in fit.filled if c not in renewed]
    came = await read_counts(conn, steps.count_new_values(asked))
    absent += [c for c, count in zip(asked, came, strict=True) if not count]
    hidden = await hidden_columns(conn, table)
    names = [c.name for c in absent] + hidden
    if names:
        counts = await read_counts(conn, steps.count_lost(names))
        lost = {name: count for name, count in zip(names, counts, strict=True) if count}
        if lost:
            # 숨긴 컬럼은 이름을 알리지 않고 한데 센다.
            report["losing"] = {name: n for name, n in lost.items() if name not in hidden}
            if unseen := sum(n for name, n in lost.items() if name in hidden):
                report["losing"][""] = unseen
            stops.append("missing_columns")
            # 보내는 쪽에는 그쪽이 부르는 이름만 알린다. 표에만 있는 컬럼은 화면에서 본다.
            known = feed.columns.values()
            report["columns"] = [
                feed.name_of(c) for c in absent if c.name in lost and c.column_id in known
            ]
            report["lost"] = [c.label for c in absent if c.name in lost]
            report["blank"] = [
                feed.name_of(c) for c in absent if c.name in lost and c in fit.filled
            ]
            report["lost_hidden"] = len(lost.keys() & set(hidden))
    if report["left_out"]:
        # 빠진 행이 어느 묶음의 것인지 알 수 없다. 표에 있던 행이면, 보냈는데도 지워진다.
        stops.append("wrong_and_deleted")
    siblings = await _find_siblings(conn, batch_id, table, told)
    if siblings and (await read_counts(conn, steps.count_split(siblings)))[0]:
        stops.append("group_split")
    return report


async def _look_for_vanished(
    conn: psycopg.AsyncConnection,
    steps: GroupSql,
    table: Table,
    renewed: list[Column],
    there: int,
) -> tuple[list[Column], int] | None:
    """지우는 행이 많을 때, 정말 없어지는 행도 많은가. 아니면 None.

    접수번호처럼 새로 낼 때마다 모든 행에서 달라지는 컬럼이 있으면, 한 줄만 고쳐도 모든 행이
    지워지고 새로 들어온다. 사람이 그런 컬럼이라고 정한 것만 빼고 견준다. 그래도 많으면, 그래 보이는
    컬럼을 찾아 그것까지 뺐을 때 없어지는 행의 수와 함께 돌려준다. 고르는 것은 사람이 한다.
    """

    async def count(left_out: list[Column]) -> tuple[int, bool]:
        seen = [c for c in columns if c not in left_out]
        lost, thinned = await read_counts(conn, steps.count_vanished(seen, GONE_SHARE, _FEW_GONE))
        return lost, bool(thinned) or lost > max(there * GONE_SHARE, _FEW_GONE)

    columns = [c for c in table.columns if not c.generated]
    values = await read_counts(conn, steps.count_old_values(columns))
    # 비어 있던 컬럼이 채워진 것으로는 아무것도 잃지 않는다.
    known = renewed + [c for c, n in zip(columns, values, strict=True) if not n]
    lost, many = await count(known)
    if not many:
        return None
    rest = [c for c in columns if c not in known and c.column_id not in steps.group_ids]
    looks: list[int] = []
    # 한 번에 물을 수 있는 칸의 수가 정해져 있다.
    for start in range(0, len(rest), 100):
        some = rest[start : start + 100]
        looks += await read_counts(conn, steps.look_for_renewed(some, _FEW_GONE))
    numbers = [c for c, yes in zip(rest, looks[::2], strict=True) if yes]
    orders = [c for c, yes in zip(rest, looks[1::2], strict=True) if yes]
    guess: list[Column] = []
    for more in (numbers, [*numbers, *orders] if orders else []):
        # 남는 컬럼이 없으면 무엇이 없어지는지 알 수 없다.
        if many and more and len(more) < len(rest):
            fewer, many = await count(known + more)
            if fewer < lost:
                guess, lost = more, fewer
    return guess, lost


async def _find_siblings(
    conn: psycopg.AsyncConnection, batch_id: int, table: Table, told: Announcement
) -> list[int]:
    """같은 수집에서 이 표에 먼저 들어간 다른 조각."""
    cursor = await conn.execute(
        "SELECT batch_id FROM load.batch WHERE service = %s AND run_id = %s"
        " AND status = 'loaded' AND batch_id <> %s AND table_id = %s",
        [told.source.service, told.source.run_id, batch_id, table.table_id],
    )
    return [row[0] for row in await cursor.fetchall()]


def _judge(report: dict[str, Any]) -> dict[str, Any]:
    """빼고 넣는 행을 세고, 사람에게 물어야 하는 까닭을 적는다."""
    allowed = report["rows_read"] * WRONG_SHARE
    wrong = sum(report["rejected"].values()) + report["quarantined"]
    stops: list[Stop] = []
    if wrong > allowed:
        stops.append("too_many_wrong")
    if report["superseded"] > allowed:
        stops.append("too_many_superseded")
    return report | {"left_out": wrong + report["superseded"], "stops": stops}


def _accepted(report: dict[str, Any], before: dict[str, Any] | None) -> bool:
    """멈출 까닭이 없거나, 사람이 그것을 보고 넣기로 했는가."""
    if not report["stops"]:
        return True
    seen = before["accepted"] if before else None
    return (
        seen is not None
        and seen.get("confirmed_at") == report.get("confirmed_at")
        and set(report["stops"]) <= set(seen["stops"])
        and report["left_out"] <= seen["left_out"]
        and report["changed"] <= seen["changed"]
        and report["deleted"] <= seen.get("deleted", 0)
        and report["vanished"] <= seen.get("vanished", seen.get("deleted", 0))
        # 같은 까닭이어도, 다른 컬럼이나 더 많은 값을 잃게 되면 다시 묻는다.
        and all(n <= seen.get("losing", {}).get(name, 0) for name, n in report["losing"].items())
    )


async def _settle(
    conn: psycopg.AsyncConnection,
    told: Announcement,
    batch_id: int,
    status: str,
    report: dict[str, Any],
) -> dict[str, Any]:
    """결과를 적고 받은 행을 치운다."""
    places = ["staged_row", "part"]
    if status != "loaded":
        places.append("batch_group")
    for place in places:
        await conn.execute(
            sql.SQL("DELETE FROM {} WHERE batch_id = %s").format(sql.Identifier("load", place)),
            [batch_id],
        )
    await conn.execute(
        """
        UPDATE load.batch SET status = %(status)s, report = %(report)s, plan = NULL,
            loaded_at = CASE WHEN %(loaded)s THEN now() END,
            load_order = CASE WHEN %(loaded)s THEN nextval('load.load_order') END,
            accepted = CASE WHEN %(loaded)s THEN accepted END
        WHERE batch_id = %(batch)s
        """,
        {
            "status": status,
            "report": Jsonb(report),
            "loaded": status == "loaded",
            "batch": batch_id,
        },
    )
    return _answer(_named(told), batch_id, status, report)


async def refresh_counts(conn: psycopg.AsyncConnection, answers: Sequence[dict[str, Any]]) -> None:
    """많이 달라진 표의 줄 수를 다시 어림한다.

    DB가 스스로 하기도 하지만, 조각이 쉬지 않고 오면 표가 늘 잠겨 있어 하지 못한다.
    """
    batches = [a["batch_id"] for a in answers if a.get("state") == "loaded" and a["batch_id"]]
    cursor = await conn.execute(
        """
        SELECT t.name FROM catalog.table_entry t
        JOIN pg_stat_user_tables s ON s.schemaname = 'business' AND s.relname = t.name
        JOIN pg_class c ON c.oid = s.relid
        WHERE t.table_id IN (SELECT table_id FROM load.batch WHERE batch_id = ANY (%s))
          AND s.n_mod_since_analyze > 1000 + greatest(c.reltuples, 0) * 0.1
        """,
        [batches],
    )
    for (name,) in await cursor.fetchall():
        await conn.execute(
            sql.SQL("ANALYZE (SKIP_LOCKED) {}").format(sql.Identifier("business", name))
        )
