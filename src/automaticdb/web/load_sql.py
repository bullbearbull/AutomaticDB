"""대기 표의 행을 검사하고, 업무 표에 넣고, 되돌리는 SQL.

값은 대기 표에서 업무 표로 DB 안에서만 옮긴다. 이름은 컬럼 사전에서 온 것만 쓴다.
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg
from psycopg import sql

from automaticdb.loading.values import FROM_DATABASE, ColumnType

#: 업무 표마다 붙는 칸. 사전에는 적지 않는다.
_ROW_REF = sql.Identifier("t", "_row_ref")


@dataclass(frozen=True)
class Column:
    column_id: int
    name: str
    label: str
    type: ColumnType
    is_key: bool
    required: bool
    #: 프로그램이 붙이는 번호.
    generated: bool
    replacement: str | None
    #: 이 컬럼이 가리키는 표와 그 키.
    parent: tuple[str, str] | None


@dataclass(frozen=True)
class Table:
    table_id: int
    name: str
    label: str
    columns: tuple[Column, ...]
    #: 행마다 어디에서 왔는지를 적는 칸이 있는가. 지어낸 자료의 표에는 없다.
    loadable: bool

    @property
    def place(self) -> sql.Identifier:
        return sql.Identifier("business", self.name)


async def read_table(conn: psycopg.AsyncConnection, name: str) -> Table | None:
    cursor = await conn.execute(
        """
        SELECT t.table_id, t.label, e.column_id, e.name, e.label,
               format_type(a.atttypid, a.atttypmod), e.is_key, a.attnotnull,
               a.attidentity <> '', e.replacement, pt.name, pc.name,
               EXISTS (SELECT 1 FROM pg_attribute r
                       WHERE r.attrelid = c.oid AND r.attname = '_row_ref')
        FROM catalog.table_entry t
        JOIN catalog.column_entry e USING (table_id)
        JOIN pg_class c ON c.relname = t.name AND c.relnamespace = 'business'::regnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = e.name AND NOT a.attisdropped
        LEFT JOIN catalog.relation r ON r.from_column = e.column_id
        LEFT JOIN catalog.column_entry pc ON pc.column_id = r.to_column
        LEFT JOIN catalog.table_entry pt ON pt.table_id = pc.table_id
        WHERE t.name = %s AND t.hidden_at IS NULL AND e.hidden_at IS NULL
        ORDER BY e.position
        """,
        [name],
    )
    rows = await cursor.fetchall()
    if not rows:
        return None
    columns = tuple(
        Column(
            column_id=row[2],
            name=row[3],
            label=row[4],
            type=FROM_DATABASE.get(row[5], "text"),
            is_key=row[6],
            required=row[7],
            generated=row[8],
            replacement=row[9],
            parent=(row[10], row[11]) if row[10] else None,
        )
        for row in rows
    )
    known = all(row[5] in FROM_DATABASE for row in rows)
    return Table(rows[0][0], name, rows[0][1], columns, loadable=rows[0][12] and known)


class LoadSql:
    """묶음 하나를 표 하나에 넣는다. `filled`는 대기 표의 칸과 차례가 같다.

    `newer`는 이미 들어 있는, 이 묶음보다 나중의 묶음이다. 프로그램이 보낸 조각은 수집한 차례와
    다르게 올 수 있어 본다. 그 묶음이 넣었거나 그대로라고 본 행은 건드리지 않는다.
    """

    def __init__(
        self, table: Table, filled: list[Column], batch_id: int, newer: list[int] | None = None
    ) -> None:
        self._table = table
        self._filled = filled
        self._batch = sql.Literal(batch_id)
        self._keys = [c for c in filled if c.is_key]
        self._staged = sql.SQL("load.staged_row AS s")
        self._mine = sql.SQL("s.batch_id = {}").format(self._batch)
        self._newer = as_ids(newer) if newer else None

    def _cell(self, column: Column, alias: str = "s") -> sql.Composed:
        # 배열은 1부터 센다. 타입의 이름은 정해 둔 목록에서 온 것이다.
        place = sql.SQL("{}[{}]").format(
            sql.Identifier(alias, "cells"), sql.Literal(self._filled.index(column) + 1)
        )
        return sql.SQL("CAST({} AS {})").format(place, sql.SQL(column.type))

    def _sealed(self, column: Column) -> sql.Composed:
        return sql.SQL("s.sealed[{}]").format(sql.Literal(self._filled.index(column) + 1))

    def _same_key(self) -> sql.Composed:
        return sql.SQL(" AND ").join(
            sql.SQL("{} = {}").format(sql.Identifier("t", c.name), self._cell(c))
            for c in self._keys
        )

    def _changed(self) -> sql.Composable:
        """값이 다르고, 고쳐도 되는 것."""
        return sql.SQL("({} AND {})").format(self._differs(), self._open())

    def _open(self) -> sql.Composable:
        """더 나중의 묶음이 넣거나 본 행이 아닌 것."""
        if self._newer is None:
            return sql.SQL("true")
        return sql.SQL(
            "(t._batch_id <> ALL ({newer}) AND NOT EXISTS (SELECT 1 FROM load.row_seen n"
            " WHERE n.table_id = {table} AND n.row_ref = t._row_ref"
            " AND n.batch_id = ANY ({newer})))"
        ).format(newer=self._newer, table=sql.Literal(self._table.table_id))

    def _differs(self) -> sql.Composable:
        parts = [
            sql.SQL("{} IS DISTINCT FROM {}").format(sql.Identifier("t", c.name), self._cell(c))
            for c in self._filled
            if not c.is_key
        ]
        return sql.SQL("({})").format(sql.SQL(" OR ").join(parts)) if parts else sql.SQL("false")

    # 검사

    def orphans(self, *, whole: bool = False) -> list[sql.Composed]:
        """가리키는 행이 없는 것. 자기 표를 가리키면 함께 온 행도 본다.

        표를 통째로 바꿀 때(`whole`)는 함께 온 행만 본다. 표에 있던 행은 지워진다.
        """
        found = []
        for column in self._filled:
            if column.parent is None:
                continue
            table, key = column.parent
            there: sql.Composable = sql.SQL(
                " AND NOT EXISTS (SELECT 1 FROM {} p WHERE {} = {})"
            ).format(
                sql.Identifier("business", table), sql.Identifier("p", key), self._cell(column)
            )
            if whole and table == self._table.name:
                there = sql.SQL("")
            here: sql.Composable = sql.SQL("")
            own = next((c for c in self._keys if c.name == key), None)
            if table == self._table.name and own is not None:
                here = sql.SQL(
                    " AND NOT EXISTS (SELECT 1 FROM load.staged_row o"
                    " WHERE o.batch_id = {} AND o.error IS NULL AND {} = {})"
                ).format(self._batch, self._cell(own, "o"), self._cell(column))
            found.append(
                sql.SQL(
                    "UPDATE {} SET error = 'fk_orphan', error_column = {}"
                    " WHERE {} AND s.error IS NULL AND {} IS NOT NULL{}{}"
                ).format(
                    self._staged,
                    sql.Literal(column.name),
                    self._mine,
                    self._cell(column),
                    there,
                    here,
                )
            )
        if not found:
            return []
        # 거절되는 행을 가리키는 행도 거절한다. 한 문장이 적은 오류는 다음 문장에서야 보이므로,
        # 새로 거절되는 행이 없어질 때까지 되풀이한다.
        again = sql.SQL(" ").join(
            sql.SQL("{}; GET DIAGNOSTICS hit = ROW_COUNT; changed := changed + hit;").format(one)
            for one in found
        )
        return [
            sql.SQL(
                "DO $do$ DECLARE changed bigint := 1; hit bigint; BEGIN WHILE changed > 0 LOOP"
                " changed := 0; {} END LOOP; END $do$"
            ).format(again)
        ]

    def _ranked(self, picked: sql.Composable) -> sql.Composed:
        return sql.SQL(
            "SELECT s.line, {} FROM {} WHERE {} AND s.error IS NULL"
            " WINDOW w AS (PARTITION BY {} ORDER BY s.line"
            " ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)"
        ).format(
            picked, self._staged, self._mine, sql.SQL(", ").join(self._cell(c) for c in self._keys)
        )

    def has_repeats(self) -> sql.Composed:
        """받은 것 안에 키가 겹친 행이 있는가. 거의 없으므로, 있을 때만 어느 행인지 찾는다."""
        return sql.SQL(
            "SELECT EXISTS (SELECT 1 FROM {} WHERE {} AND s.error IS NULL"
            " GROUP BY {} HAVING count(*) > 1)"
        ).format(self._staged, self._mine, sql.SQL(", ").join(self._cell(c) for c in self._keys))

    def repeated_in_append(self) -> tuple[sql.Composed, sql.Composed]:
        """더할 때 겹친 키. 파일 안에서는 첫 행만 두고, 이미 표에 있는 것은 넣지 않는다."""
        return (
            sql.SQL(
                "UPDATE {} SET error = 'pk_duplicate' FROM ({}) d"
                " WHERE {} AND s.line = d.line AND d.line <> d.kept"
            ).format(
                self._staged,
                self._ranked(sql.SQL("first_value(s.line) OVER w AS kept")),
                self._mine,
            ),
            sql.SQL(
                "UPDATE {} SET error = 'pk_duplicate' WHERE {} AND s.error IS NULL"
                " AND EXISTS (SELECT 1 FROM {} t WHERE {})"
            ).format(self._staged, self._mine, self._table.place, self._same_key()),
        )

    def same_twice(self) -> sql.Composed:
        """값까지 똑같이 겹친 행. 하나만 남긴다."""
        picked = sql.SQL(
            "last_value(s.line) OVER w AS kept,"
            " s.cells = last_value(s.cells) OVER w"
            " AND s.sealed IS NOT DISTINCT FROM last_value(s.sealed) OVER w AS same"
        )
        return sql.SQL(
            "DELETE FROM {} USING ({}) d WHERE {} AND s.line = d.line"
            " AND d.line <> d.kept AND d.same"
        ).format(self._staged, self._ranked(picked), self._mine)

    def superseded(self) -> sql.Composed:
        """키만 같고 값이 다른 행. 마지막 행만 남긴다."""
        return sql.SQL(
            "UPDATE {} SET error = 'superseded' FROM ({}) d"
            " WHERE {} AND s.line = d.line AND d.line <> d.kept"
        ).format(
            self._staged,
            self._ranked(sql.SQL("last_value(s.line) OVER w AS kept")),
            self._mine,
        )

    def compare(self) -> sql.Composed:
        """더할 행, 바뀔 행, 그대로인 행의 수."""
        if not self._keys:
            return sql.SQL("SELECT count(*), 0, 0 FROM {} WHERE {}").format(
                self._staged, self._mine
            )
        return sql.SQL(
            "SELECT count(*) FILTER (WHERE {ref} IS NULL),"
            " count(*) FILTER (WHERE {ref} IS NOT NULL AND {differs}),"
            " count(*) FILTER (WHERE {ref} IS NOT NULL AND NOT {differs})"
            " FROM {staged} LEFT JOIN {table} t ON {same} WHERE {mine}"
        ).format(
            ref=_ROW_REF,
            differs=self._changed(),
            staged=self._staged,
            table=self._table.place,
            same=self._same_key(),
            mine=self._mine,
        )

    def _gone(self) -> sql.Composable:
        """새 파일에 없는 행."""
        if not self._keys:
            return sql.SQL("t._batch_id <> {}").format(self._batch)
        return sql.SQL("NOT EXISTS (SELECT 1 FROM {} WHERE {} AND {})").format(
            self._staged, self._mine, self._same_key()
        )

    def count_gone(self) -> sql.Composed:
        # FILTER에 넣으면 행마다 대기 표를 처음부터 읽는다. WHERE에 두어야 한 번에 견준다.
        return sql.SQL(
            "SELECT (SELECT count(*) FROM {table} t WHERE {gone}), (SELECT count(*) FROM {table})"
        ).format(table=self._table.place, gone=self._gone())

    def count_linked(self, links: list[tuple[str, str, str]]) -> sql.Composed:
        """지우려는 행을 가리키는 다른 표의 행 수. 값을 꺼내지 않고 행만 센다.

        `links`는 (가리키는 표, 가리키는 컬럼, 가리켜진 컬럼).
        """
        by_child: dict[str, list[tuple[str, str]]] = {}
        for child, column, key in links:
            by_child.setdefault(child, []).append((column, key))
        counted = []
        for child, columns in by_child.items():
            points = sql.SQL(" OR ").join(
                sql.SQL(
                    "(c.{column} IS NOT NULL AND EXISTS (SELECT 1 FROM {table} t"
                    " WHERE t.{key} = c.{column} AND {gone}))"
                ).format(
                    column=sql.Identifier(column),
                    table=self._table.place,
                    key=sql.Identifier(key),
                    gone=self._gone(),
                )
                for column, key in columns
            )
            counted.append(
                sql.SQL("(SELECT count(*) FROM {} c WHERE {})").format(
                    sql.Identifier("business", child), points
                )
            )
        return sql.SQL("SELECT {}").format(sql.SQL(" + ").join(counted))

    # 넣기

    def lock(self) -> sql.Composed:
        """넣는 동안 읽기는 그대로 되고, 다른 적재만 기다린다."""
        return sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(self._table.place)

    def _keep(self, source: sql.Composable) -> sql.Composed:
        return sql.SQL(
            "INSERT INTO load.row_history (batch_id, table_id, row_ref, before)"
            # `t`라는 컬럼이 있어도 행 전체를 가리키게 `t.*`로 적는다.
            " SELECT {}, {}, t._row_ref, to_jsonb(t.*) {}"
        ).format(self._batch, sql.Literal(self._table.table_id), source)

    def delete_gone(self) -> list[sql.Composed]:
        return [
            self._keep(sql.SQL("FROM {} t WHERE {}").format(self._table.place, self._gone())),
            sql.SQL("DELETE FROM {} t WHERE {}").format(self._table.place, self._gone()),
        ]

    def update_changed(self) -> list[sql.Composed]:
        changed = sql.SQL("{} AND {} AND {}").format(self._mine, self._same_key(), self._changed())
        settings = [
            sql.SQL("{} = {}").format(sql.Identifier(c.name), self._cell(c))
            for c in self._filled
            if not c.is_key
        ]
        settings.append(
            sql.SQL("_batch_id = {}, _source_row_number = s.line, _loaded_at = now()").format(
                self._batch
            )
        )
        return [
            self._keep(
                sql.SQL("FROM {} t, {} WHERE {}").format(self._table.place, self._staged, changed)
            ),
            sql.SQL("UPDATE {} t SET {} FROM {} WHERE {}").format(
                self._table.place, sql.SQL(", ").join(settings), self._staged, changed
            ),
        ]

    def _is_new(self) -> sql.Composable:
        if not self._keys:
            return sql.SQL("")
        return sql.SQL(" AND NOT EXISTS (SELECT 1 FROM {} t WHERE {})").format(
            self._table.place, self._same_key()
        )

    def insert_new(self) -> sql.Composed:
        # 프로그램이 붙이는 번호에서 파일의 차례가 드러나지 않게 섞는다.
        return sql.SQL(
            "INSERT INTO {} ({}, _batch_id, _source_row_number)"
            " SELECT {}, {}, s.line FROM {} WHERE {}{} ORDER BY random()"
        ).format(
            self._table.place,
            sql.SQL(", ").join(sql.Identifier(c.name) for c in self._filled),
            sql.SQL(", ").join(self._cell(c) for c in self._filled),
            self._batch,
            self._staged,
            self._mine,
            self._is_new(),
        )

    def _placed(self) -> list[sql.Composable]:
        """대기 표의 행이 들어간 곳."""
        if self._keys:
            return [self._same_key()]
        return [sql.SQL("t._batch_id = {} AND t._source_row_number = s.line").format(self._batch)]

    def store_sealed(self) -> list[sql.Composed]:
        """잠근 원래 값. 앞에 있던 번호가 없어졌으면 없어졌다고 적는다.

        조회한 표를 고쳐서 다시 올리면 가린 글이 그대로 온다. 칸이 달라지지 않았으면 앞의 것을 둔다.
        """
        return [
            sql.SQL(
                "INSERT INTO load.sealed_value (column_id, row_ref, batch_id, sealed)"
                " SELECT {column}, t._row_ref, {batch}, {sealed}"
                " FROM {staged} JOIN {table} t ON {same}"
                " WHERE {mine} AND {open} AND ({sealed} IS NOT NULL OR (EXISTS"
                " (SELECT 1 FROM load.sealed_value v"
                " WHERE v.column_id = {column} AND v.row_ref = t._row_ref)"
                " AND EXISTS (SELECT 1 FROM load.row_history h"
                " WHERE h.batch_id = {batch} AND h.row_ref = t._row_ref"
                " AND h.before ->> {name} IS DISTINCT FROM {cell})))"
            ).format(
                name=sql.Literal(c.name),
                cell=self._cell(c),
                column=sql.Literal(c.column_id),
                batch=self._batch,
                sealed=self._sealed(c),
                staged=self._staged,
                table=self._table.place,
                same=same,
                mine=self._mine,
                open=self._open(),
            )
            for same in self._placed()
            for c in self._filled
            if c.replacement not in (None, "keep")
        ]

    # 프로그램이 넣는 표

    def count_kept(self) -> sql.Composed:
        """값이 다르지만 더 나중의 것이라 고치지 않는 행."""
        return sql.SQL("SELECT count(*) FROM {} JOIN {} t ON {} WHERE {} AND {} AND NOT {}").format(
            self._staged,
            self._table.place,
            self._same_key(),
            self._mine,
            self._differs(),
            self._open(),
        )

    def note_seen(self) -> sql.Composed:
        """값이 그대로인 행을 이 묶음이 보았다고 적는다. 바뀐 행과 새 행을 넣은 뒤에 부른다."""
        return sql.SQL(
            "INSERT INTO load.row_seen AS n (table_id, row_ref, batch_id)"
            " SELECT {table_id}, t._row_ref, {batch} FROM {staged} JOIN {table} t ON {same}"
            " WHERE {mine} AND t._batch_id <> {batch} AND {open}"
            " ON CONFLICT (table_id, row_ref) DO UPDATE SET batch_id = excluded.batch_id"
        ).format(
            table_id=sql.Literal(self._table.table_id),
            batch=self._batch,
            staged=self._staged,
            table=self._table.place,
            same=self._same_key(),
            mine=self._mine,
            open=self._open(),
        )


def as_ids(batches: list[int]) -> sql.Composed:
    return sql.SQL("{}::bigint[]").format(sql.Literal(batches))


def undo(table: Table, batches: list[int]) -> list[sql.Composed]:
    """이 묶음들이 더한 행을 지우고, 바꾸거나 지운 행을 앞 값으로 돌린다.

    뒤의 묶음이 또 바꾼 행이 없을 때만 부른다. 그래서 이 묶음들이 바꾼 행은 모두 `_batch_id`로
    찾는다. 함께 되돌리는 묶음끼리 같은 행을 여러 번 바꿨으면 맨 처음의 앞 값으로 돌린다.
    """
    names = {"batches": as_ids(batches), "table": table.place}
    outside = sql.SQL("(h.before ->> '_batch_id')::bigint <> ALL ({batches})").format(**names)
    return [
        sql.SQL(
            "DELETE FROM load.sealed_value v USING {table} t"
            " WHERE t._row_ref = v.row_ref AND t._batch_id = ANY ({batches}) AND NOT EXISTS"
            " (SELECT 1 FROM load.row_history h"
            " WHERE h.batch_id = ANY ({batches}) AND h.row_ref = t._row_ref AND {outside})"
        ).format(**names, outside=outside),
        sql.SQL("DELETE FROM load.sealed_value WHERE batch_id = ANY ({batches})").format(**names),
        sql.SQL("DELETE FROM load.batch_key WHERE batch_id = ANY ({batches})").format(**names),
        sql.SQL(
            "DELETE FROM load.row_seen WHERE table_id = {table_id} AND batch_id = ANY ({batches})"
        ).format(**names, table_id=sql.Literal(table.table_id)),
        sql.SQL("DELETE FROM load.batch_group WHERE batch_id = ANY ({batches})").format(**names),
        sql.SQL("DELETE FROM {table} WHERE _batch_id = ANY ({batches})").format(**names),
        sql.SQL(
            "INSERT INTO {table} SELECT r.* FROM load.row_history h,"
            " LATERAL jsonb_populate_record(NULL::{table}, h.before) r"
            " WHERE h.batch_id = ANY ({batches}) AND {outside}"
        ).format(**names, outside=outside),
        sql.SQL("DELETE FROM load.row_history WHERE batch_id = ANY ({batches})").format(**names),
    ]


async def changed_since(
    conn: psycopg.AsyncConnection, table: Table, batches: list[int]
) -> int | None:
    """이 묶음들보다 먼저 되돌려야 하는 뒤의 묶음. 여럿이면 가장 뒤의 것이다.

    이 묶음의 행을 바꾼 것만이 아니다. 같은 행이 이미 있어서 그대로 두거나 넣지 않은 묶음과, 표를
    통째로 바꾼 묶음도 이 묶음을 되돌리면 넣은 것과 표가 달라진다. 묶음마다 바꾼 조각끼리는 함께
    건드린 묶음이 있을 때만 그렇다. 묶음을 가른 컬럼이 다르면 겹치는지 알 수 없어, 겹친다고 본다.
    """
    cursor = await conn.execute(
        sql.SQL(
            """
            WITH mine AS (
                SELECT batch_id, load_order, group_by,
                       mode = 'replace' AND feed_id IS NULL AS whole
                FROM load.batch WHERE batch_id = ANY ({batches})
            ), kinds AS (
                SELECT group_by, whole, min(load_order) AS since FROM mine GROUP BY group_by, whole
            )
            SELECT its.batch_id FROM (
                SELECT m.load_order AS since, b.batch_id FROM (
                    SELECT (before ->> '_batch_id')::bigint AS mine, batch_id
                    FROM load.row_history
                    WHERE table_id = {table_id}
                      AND (before ->> '_batch_id')::bigint = ANY ({batches})
                    UNION
                    -- 가린 값은 같아도 잠근 원래 값을 새로 적은 것.
                    SELECT t._batch_id, v.batch_id
                    FROM {table} t JOIN load.sealed_value v ON v.row_ref = t._row_ref
                    WHERE t._batch_id = ANY ({batches})
                    UNION
                    SELECT one.batch_id, other.batch_id FROM load.batch_group one
                    JOIN load.batch_group other USING (group_hash)
                    WHERE one.batch_id = ANY ({batches}) AND NOT one.kept
                ) b JOIN mine m ON m.batch_id = b.mine
                UNION ALL
                SELECT k.since, b.batch_id FROM load.batch b JOIN kinds k ON b.load_order > k.since
                WHERE b.table_id = {table_id} AND b.status = 'loaded' AND CASE
                    WHEN b.mode = 'replace' AND b.feed_id IS NULL THEN true
                    WHEN b.group_by IS NOT NULL AND k.whole THEN true
                    WHEN b.group_by IS NOT NULL AND k.group_by IS NOT NULL
                        THEN b.group_by <> k.group_by
                    ELSE (b.report ->> 'unchanged')::bigint > 0
                        OR (b.report ->> 'kept_newer')::bigint > 0
                        OR b.report -> 'rejected' ? 'pk_duplicate'
                END
            ) touched JOIN load.batch its USING (batch_id)
            WHERE its.batch_id <> ALL ({batches}) AND its.table_id = {table_id}
              AND its.status = 'loaded' AND its.load_order > touched.since
            ORDER BY its.load_order DESC LIMIT 1
            """
        ).format(table_id=sql.Literal(table.table_id), batches=as_ids(batches), table=table.place)
    )
    row = await cursor.fetchone()
    return row[0] if row else None


async def hidden_columns(conn: psycopg.AsyncConnection, table: Table) -> list[str]:
    """숨겼지만 표에는 값이 남아 있는 컬럼."""
    cursor = await conn.execute(
        """
        SELECT e.name FROM catalog.column_entry e JOIN pg_attribute a ON a.attname = e.name
        WHERE a.attrelid = %s::regclass AND NOT a.attisdropped
          AND e.table_id = %s AND e.hidden_at IS NOT NULL
        ORDER BY e.position
        """,
        [f"business.{table.name}", table.table_id],
    )
    return [row[0] for row in await cursor.fetchall()]
