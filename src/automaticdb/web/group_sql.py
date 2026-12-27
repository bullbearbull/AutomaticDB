"""프로그램이 보낸 자료를 묶음마다 통째로 바꾸는 SQL.

보낸 행에 나온 열쇠의 값마다, 표에서 그 값이 같은 행을 모두 새 행으로 바꾼다. 행마다 키가 없는
표에만 쓴다. 바꿀 묶음은 `load.batch_group`에 먼저 적고, 나머지는 모두 거기에 적힌 것만 본다.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from psycopg import sql

from automaticdb.loading.grouping import group_hash
from automaticdb.web.load_sql import Column, LoadSql, Table, as_ids

#: 1부터 이어지는 차례일 수 있는 글자.
_ORDER = "^(0|[1-9][0-9]{0,8})$"
#: 새로 낸 번호를 찾을 때 보는 묶음의 수. 찾은 것은 모든 행으로 다시 세고, 사람이 고른다.
_SAMPLE = 100


def _plain(column: Column, value: sql.Composable) -> sql.Composable:
    """견줄 때의 값. 끝에 붙은 0이 달라도 같은 수다."""
    return sql.SQL("trim_scale({})").format(value) if column.type == "numeric" else value


class GroupSql(LoadSql):
    """조각 하나로 표의 묶음들을 바꾼다. `keys`는 묶음을 가르는 컬럼이다."""

    def __init__(
        self, table: Table, filled: list[Column], batch_id: int, keys: Sequence[Column]
    ) -> None:
        super().__init__(table, filled, batch_id)
        # 보내는 쪽이 열쇠를 적은 차례는 달라질 수 있다.
        self._group_by = sorted(keys, key=lambda column: column.column_id)
        #: 묶음을 가른 컬럼의 번호. 이것이 같은 조각끼리만 해시를 견준다.
        self.group_ids = [column.column_id for column in self._group_by]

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

    def _new_value(self, column: Column) -> sql.Composable:
        if column in self._filled:
            return _plain(column, self._cell(column))
        return sql.SQL("CAST(NULL AS {})").format(sql.SQL(column.type))

    def _old_value(self, column: Column) -> sql.Composable:
        return _plain(column, sql.Identifier("t", column.name))

    # 바꿀 묶음 고르기

    def note_groups(self) -> sql.Composed:
        return sql.SQL(
            "INSERT INTO load.batch_group (batch_id, group_hash) SELECT DISTINCT {}, {}"
            " FROM {} WHERE {}"
        ).format(self._batch, self._hash_new(), self._staged, self._mine)

    def count_unlike(self, newer: list[int]) -> sql.Composed:
        """더 나중의 묶음 가운데, 표를 통째로 바꿨거나 다른 컬럼으로 묶음을 가른 것."""
        return sql.SQL(
            "SELECT count(*) FROM load.batch b WHERE b.batch_id = ANY ({})"
            " AND b.mode = 'replace' AND b.group_by IS DISTINCT FROM {}"
        ).format(as_ids(newer), as_ids(self.group_ids))

    def keep_all(self) -> list[sql.Composed]:
        """모든 묶음을 두고, 온 행을 뺀다. 더 나중의 것이 무엇을 바꿨는지 견줄 수 없을 때 쓴다."""
        return [
            sql.SQL("UPDATE load.batch_group g SET kept = true WHERE g.batch_id = {}").format(
                self._batch
            ),
            sql.SQL("DELETE FROM {} WHERE {}").format(self._staged, self._mine),
        ]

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
        """표의 행과 값이 모두 같은 새 행을 하나씩 짝짓는다. 5와 5.0은 같은 값이다.

        둘을 이어 붙이지 않고 한데 모아 센다. 견줄 글자에 색인이 없어, 이어 붙이면 행마다 모든 행과
        견줄 수 있다.
        """
        columns = [c for c in self._table.columns if not c.generated]
        new = sql.SQL(", ").join(self._new_value(c) for c in columns)
        old = sql.SQL(", ").join(self._old_value(c) for c in columns)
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

    def count_deleted(self, share: float, few: int) -> sql.Composed:
        """지우는 행, 바꿀 묶음에 있던 행, 그리고 행이 많이 없어지는 묶음의 수.

        `few`행을 넘게, 그리고 있던 행의 `share`를 넘게 지우면 많이 없어지는 것이다.
        """
        return sql.SQL(
            "SELECT coalesce(sum(gone), 0)::bigint, coalesce(sum(there), 0)::bigint,"
            " count(*) FILTER (WHERE gone > greatest(there * {share}, {few}))"
            " FROM (SELECT count(*) AS there, count(*) - count(s.line) AS gone"
            " FROM {table} t LEFT JOIN {staged} ON {mine} AND s.same_as = t._row_ref"
            " WHERE {groups} GROUP BY {hash}) per_group"
        ).format(
            share=sql.Literal(share),
            few=sql.Literal(few),
            table=self._table.place,
            staged=self._staged,
            mine=self._mine,
            groups=self._groups(),
            hash=self._hash_old(),
        )

    def count_old_values(self, columns: Sequence[Column]) -> sql.Composed:
        """컬럼마다, 바꿀 묶음에 이미 있는 값의 수."""
        return sql.SQL("SELECT {} FROM {} t WHERE {}").format(
            sql.SQL(", ").join(
                sql.SQL("count({})").format(sql.Identifier("t", c.name)) for c in columns
            ),
            self._table.place,
            self._groups(),
        )

    def count_new_values(self, columns: Sequence[Column]) -> sql.Composed:
        """컬럼마다, 이번에 온 값의 수."""
        return sql.SQL("SELECT {} FROM {} WHERE {}").format(
            sql.SQL(", ").join(
                sql.SQL("count(s.cells[{}])").format(sql.Literal(self._filled.index(c) + 1))
                for c in columns
            ),
            self._staged,
            self._mine,
        )

    def count_vanished(self, seen: Sequence[Column], share: float, few: int) -> sql.Composed:
        """`seen`의 값만 보아, 새것에 짝이 없는 행과 그런 행이 많은 묶음의 수.

        같은 값의 행이 셋에서 둘로 줄었으면 하나가 없어진 것이다.
        """
        return sql.SQL(
            "SELECT coalesce(sum(lost), 0)::bigint,"
            " count(*) FILTER (WHERE lost > greatest(there * {share}, {few}))"
            " FROM (SELECT sum(old) AS there, sum(greatest(old - new, 0)) AS lost"
            " FROM (SELECT hash, count(*) FILTER (WHERE was) AS old,"
            " count(*) FILTER (WHERE NOT was) AS new FROM ("
            'SELECT {old_hash} AS hash, true AS was, ROW({old})::text COLLATE "C" AS whole'
            " FROM {table} t WHERE {groups}"
            ' UNION ALL SELECT {new_hash}, false, ROW({new})::text COLLATE "C"'
            " FROM {staged} WHERE {mine}) both_sides GROUP BY hash, whole) per_row"
            " GROUP BY hash) per_group"
        ).format(
            share=sql.Literal(share),
            few=sql.Literal(few),
            old_hash=self._hash_old(),
            new_hash=self._hash_new(),
            old=sql.SQL(", ").join(self._old_value(c) for c in seen),
            new=sql.SQL(", ").join(self._new_value(c) for c in seen),
            table=self._table.place,
            groups=self._groups(),
            staged=self._staged,
            mine=self._mine,
        )

    def look_for_renewed(self, columns: Sequence[Column], few: int) -> sql.Composed:
        """컬럼마다, 새로 낸 번호처럼 보이는가와 줄의 차례처럼 보이는가.

        묶음 안에서 모두 같던 값이 모두 같은 다른 값이 되었으면 새로 낸 번호다. 앞뒤 모두 빈 곳 없이
        이어지는 수이면 줄의 차례다. 새 행이 `few`개를 넘게 온 묶음만 본다. 작은 묶음에서는 우연히
        그럴 수 있다.
        """

        def side(value: Callable[[Column], sql.Composable]) -> sql.Composed:
            parts = [
                sql.SQL(
                    "min({text}) AS {low}, count({text}) = count(*) AND min({text}) = max({text})"
                    " AS {one}, count({number}) = count(*)"
                    " AND max({number}) - min({number}) + 1 = count(*)"
                    " AND sum({number}) * 2 = count(*) * (max({number}) + min({number})) AS {row}"
                ).format(
                    text=sql.SQL('CAST({} AS text) COLLATE "C"').format(value(c)),
                    number=sql.SQL(
                        "CASE WHEN CAST({value} AS text) ~ {order}"
                        " THEN CAST(CAST({value} AS text) AS bigint) END"
                    ).format(value=value(c), order=sql.Literal(_ORDER)),
                    low=sql.Identifier(f"low{index}"),
                    one=sql.Identifier(f"one{index}"),
                    row=sql.Identifier(f"row{index}"),
                )
                for index, c in enumerate(columns)
            ]
            return sql.SQL(", ").join(parts)

        answers = [
            sql.SQL(
                "coalesce(bool_and(o.{one} AND n.{one}) AND bool_or(o.{low} <> n.{low}), false),"
                " coalesce(bool_and(o.{row} AND n.{row}), false)"
            ).format(
                low=sql.Identifier(f"low{index}"),
                one=sql.Identifier(f"one{index}"),
                row=sql.Identifier(f"row{index}"),
            )
            for index in range(len(columns))
        ]
        return sql.SQL(
            "WITH picked AS MATERIALIZED (SELECT {new_hash} AS hash FROM {staged}"
            " WHERE {mine} AND s.same_as IS NULL GROUP BY 1 HAVING count(*) > {few}"
            " ORDER BY 1 LIMIT {sample})"
            " SELECT {answers} FROM"
            " (SELECT {old_hash} AS hash, {old} FROM {table} t"
            " WHERE {old_hash} IN (SELECT hash FROM picked) GROUP BY 1 HAVING count(*) > {few}) o"
            " JOIN (SELECT {new_hash} AS hash, {new} FROM {staged}"
            " WHERE {mine} AND {new_hash} IN (SELECT hash FROM picked) GROUP BY 1) n USING (hash)"
        ).format(
            answers=sql.SQL(", ").join(answers),
            old_hash=self._hash_old(),
            old=side(self._old_value),
            table=self._table.place,
            new_hash=self._hash_new(),
            new=side(self._new_value),
            staged=self._staged,
            mine=self._mine,
            few=sql.Literal(few),
            sample=sql.Literal(_SAMPLE),
        )

    def count_lost(self, absent: Sequence[str]) -> sql.Composed:
        """이번에 채우지 않는 컬럼마다, 지우는 행에 있던 값의 수."""
        return sql.SQL("SELECT {} FROM {} t WHERE {}").format(
            sql.SQL(", ").join(
                sql.SQL("count({})").format(sql.Identifier("t", name)) for name in absent
            ),
            self._table.place,
            self._gone(),
        )

    def count_split(self, siblings: list[int]) -> sql.Composed:
        """지우는 행 가운데, 같은 수집의 다른 조각(`siblings`)이 이미 보낸 묶음에 있는 것."""
        return sql.SQL(
            "SELECT count(*) FROM {table} t WHERE {gone} AND (t._batch_id = ANY ({siblings})"
            " OR {hash} IN (SELECT o.group_hash FROM load.batch_group o"
            " WHERE NOT o.kept AND o.batch_id = ANY ({siblings})))"
        ).format(
            table=self._table.place,
            gone=self._gone(),
            hash=self._hash_old(),
            siblings=as_ids(siblings),
        )

    # 넣기

    def _is_new(self) -> sql.Composable:
        return sql.SQL(" AND s.same_as IS NULL")

    def _placed(self) -> list[sql.Composable]:
        # 짝지은 행의 잠근 값도 새것을 적는다. 가린 글이 같아도 원래 값은 다를 수 있다.
        return [*super()._placed(), sql.SQL("t._row_ref = s.same_as")]
