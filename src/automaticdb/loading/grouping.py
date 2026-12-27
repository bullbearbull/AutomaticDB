"""묶음마다 통째로 바꾸는 자료에서, 어느 행이 같은 묶음인지 가르는 해시."""

from __future__ import annotations

from collections.abc import Sequence

from psycopg import sql


def group_hash(columns: Sequence[sql.Composable]) -> sql.Composed:
    """열쇠의 값이 모두 같으면 같고, 하나라도 다르면 다른 해시. 빈 값도 값 하나로 본다.

    색인을 만들 때와 찾을 때 똑같이 적어야 색인을 쓴다. 색인에는 언제나 같은 답을 내는 함수만
    쓸 수 있는데, 글자를 바이트로 바꾸는 함수는 그렇지 않다. 그래서 역슬래시를 겹쳐 적고 타입을
    바꾼다.
    """
    parts = [
        sql.SQL(r"sha256(CAST(replace(coalesce({}, ''), '\', '\\') AS bytea))").format(column)
        for column in columns
    ]
    return sql.SQL("sha256({})").format(sql.SQL(" || ").join(parts))
