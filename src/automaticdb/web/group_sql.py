"""프로그램이 보낸 자료를 묶음마다 통째로 바꾸는 SQL.

보낸 행에 나온 열쇠의 값마다, 표에서 그 값이 같은 행을 모두 새 행으로 바꾼다. 행마다 키가 없는
표에만 쓴다. 바꿀 묶음은 `load.batch_group`에 먼저 적고, 나머지는 모두 거기에 적힌 것만 본다.
"""

from __future__ import annotations

from collections.abc import Sequence

from psycopg import sql

from automaticdb.loading.grouping import group_hash
from automaticdb.web.load_sql import Column, LoadSql, Table, as_ids


class GroupSql(LoadSql):
    """조각 하나로 표의 묶음들을 바꾼다. `keys`는 묶음을 가르는 컬럼이다."""

    def __init__(
        self, table: Table, filled: list[Column], batch_id: int, keys: Sequence[Column]
    ) -> None:
        super().__init__(table, filled, batch_id)
        # 보내는 쪽이 열쇠를 적은 차례는 달라질 수 있다.
        self._group_by = sorted(keys, key=lambda column: column.column_id)

    def _hash_new(self) -> sql.Composable:
        return group_hash([self._cell(c) for c in self._group_by])

    def _hash_old(self) -> sql.Composable:
        return group_hash([sql.Identifier("t", c.name) for c in self._group_by])

    def _groups(self) -> sql.Composable:
        """바꿀 묶음에 있는 행."""
        return sql.SQL(
            "{} IN (SELECT g.group_hash FROM load.batch_group g"
            " WHERE g.batch_id = {} AND NOT g.kept)"
        ).format(self._hash_old(), self._batch)

    # 바꿀 묶음 고르기

    def note_groups(self) -> sql.Composed:
        return sql.SQL(
            "INSERT INTO load.batch_group (batch_id, group_hash) SELECT DISTINCT {}, {}"
            " FROM {} WHERE {}"
        ).format(self._batch, self._hash_new(), self._staged, self._mine)

    def keep_newer(self, newer: list[int]) -> list[sql.Composed]:
        """더 나중의 묶음이 이미 보냈거나 그 행이 있는 묶음은 두고, 온 행을 뺀다."""
        return [
            sql.SQL(
                "UPDATE load.batch_group g SET kept = true WHERE g.batch_id = {batch} AND ("
                "EXISTS (SELECT 1 FROM load.batch_group o WHERE o.group_hash = g.group_hash"
                " AND NOT o.kept AND o.batch_id = ANY ({newer}))"
                " OR EXISTS (SELECT 1 FROM {table} t WHERE {hash} = g.group_hash"
                " AND t._batch_id = ANY ({newer})))"
            ).format(
                batch=self._batch,
                newer=as_ids(newer),
                table=self._table.place,
                hash=self._hash_old(),
            ),
            sql.SQL(
                "DELETE FROM {} WHERE {} AND {} IN (SELECT g.group_hash FROM load.batch_group g"
                " WHERE g.batch_id = {} AND g.kept)"
            ).format(self._staged, self._mine, self._hash_new(), self._batch),
        ]

    def pair_same(self) -> sql.Composed:
        """표의 행과 값이 모두 같은 새 행을 하나씩 짝짓는다.

        둘을 이어 붙이지 않고 한데 모아 센다. 견줄 글자에 색인이 없어, 이어 붙이면 행마다 모든 행과
        견줄 수 있다.
        """
        columns = [c for c in self._table.columns if not c.generated]
        new = sql.SQL(", ").join(
            self._cell(c)
            if c in self._filled
            else sql.SQL("CAST(NULL AS {})").format(sql.SQL(c.type))
            for c in columns
        )
        old = sql.SQL(", ").join(sql.Identifier("t", c.name) for c in columns)
        side = sql.SQL(
            "SELECT {line} AS line, {ref} AS ref, whole, row_number() OVER (PARTITION BY whole)"
            ' AS nth FROM (SELECT {one}, ROW({values})::text COLLATE "C" AS whole'
            " FROM {source} WHERE {which}) {name}"
        )
        return sql.SQL(
            "UPDATE {staged} SET same_as = pair.ref FROM ("
            " SELECT max(line) AS line, (array_agg(ref) FILTER (WHERE ref IS NOT NULL))[1] AS ref"
            " FROM ({new} UNION ALL {old}) both_sides GROUP BY whole, nth HAVING count(*) = 2"
            ") pair WHERE {mine} AND s.line = pair.line"
        ).format(
            staged=self._staged,
            new=side.format(
                line=sql.SQL("line"),
                ref=sql.SQL("NULL::uuid"),
                one=sql.SQL("s.line"),
                values=new,
                source=self._staged,
                which=self._mine,
                name=sql.SQL("new_side"),
            ),
            old=side.format(
                line=sql.SQL("NULL::bigint"),
                ref=sql.SQL("_row_ref"),
                one=sql.SQL("t._row_ref"),
                values=old,
                source=sql.SQL("{} t").format(self._table.place),
                which=self._groups(),
                name=sql.SQL("old_side"),
            ),
            mine=self._mine,
        )

    # 세기

    def compare(self) -> sql.Composed:
        return sql.SQL(
            "SELECT count(*) - count(s.same_as), 0, count(s.same_as) FROM {} WHERE {}"
        ).format(self._staged, self._mine)

    def _gone(self) -> sql.Composable:
        """바꿀 묶음에 있는데 새것에 똑같은 행이 없는 행."""
        return sql.SQL(
            "({} AND NOT EXISTS (SELECT 1 FROM {} WHERE {} AND s.same_as = t._row_ref))"
        ).format(self._groups(), self._staged, self._mine)

    def count_gone(self) -> sql.Composed:
        return sql.SQL(
            "SELECT (SELECT count(*) FROM {table} t WHERE {gone}),"
            " (SELECT count(*) FROM {table} t WHERE {groups})"
        ).format(table=self._table.place, gone=self._gone(), groups=self._groups())

    def count_lost(self, absent: Sequence[Column]) -> sql.Composed:
        """지우는 행 가운데, 이번에 오지 않은 컬럼에 값이 있는 것."""
        return sql.SQL("SELECT count(*) FROM {} t WHERE {} AND num_nonnulls({}) > 0").format(
            self._table.place,
            self._gone(),
            sql.SQL(", ").join(sql.Identifier("t", c.name) for c in absent),
        )

    def count_split(self, siblings: list[int]) -> sql.Composed:
        """지우는 행 가운데, 같은 수집의 다른 조각(`siblings`)이 이미 보낸 묶음에 있는 것."""
        return sql.SQL(
            "SELECT count(*) FROM {} t WHERE {} AND {} IN (SELECT o.group_hash"
            " FROM load.batch_group o WHERE NOT o.kept AND o.batch_id = ANY ({}))"
        ).format(self._table.place, self._gone(), self._hash_old(), as_ids(siblings))

    # 넣기

    def _is_new(self) -> sql.Composable:
        return sql.SQL(" AND s.same_as IS NULL")

    def _placed(self) -> list[sql.Composable]:
        # 짝지은 행의 잠근 값도 새것을 적는다. 가린 글이 같아도 원래 값은 다를 수 있다.
        return [*super()._placed(), sql.SQL("t._row_ref = s.same_as")]
