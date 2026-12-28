"""지어낸 자료. 조회를 시험해 보는 데에 쓴다.

집행 계정으로 도는 별도의 프로세스다.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg

from automaticdb.layout import DATABASE, Layout
from automaticdb.postgres import WRITER_ROLE

_TABLES = """
CREATE TABLE business.sample_supplier (
    supplier_id   bigint PRIMARY KEY,
    supplier_name text NOT NULL,
    contact_name  text
);
CREATE TABLE business.sample_purchase_order (
    order_no    text PRIMARY KEY,
    supplier_id bigint NOT NULL REFERENCES business.sample_supplier,
    ordered_on  date NOT NULL,
    amount_krw  numeric,
    is_canceled boolean NOT NULL
);
"""

#: 표의 이름, 화면의 이름, 한 줄의 뜻, 설명
_TABLE_ENTRIES = [
    ("sample_supplier", "거래처(예시)", "거래처 1곳", "예시로 만든 데이터입니다."),
    (
        "sample_purchase_order",
        "발주내역(예시)",
        "발주 1건",
        "예시로 만든 데이터입니다. 취소한 발주도 들어 있습니다.",
    ),
]

#: 표, 컬럼, 화면의 이름, 설명, 단위, 기본 키인가, 민감도
_COLUMN_ENTRIES = [
    ("sample_supplier", "supplier_id", "거래처 번호", "", None, True, "L0"),
    ("sample_supplier", "supplier_name", "거래처명", "", None, False, "L0"),
    (
        "sample_supplier",
        "contact_name",
        "담당자",
        "비어 있으면 모른다는 뜻입니다.",
        None,
        False,
        "L2",
    ),
    ("sample_purchase_order", "order_no", "발주번호", "", None, True, "L0"),
    (
        "sample_purchase_order",
        "supplier_id",
        "거래처 번호",
        "sample_supplier.supplier_id를 참조합니다.",
        None,
        False,
        "L0",
    ),
    ("sample_purchase_order", "ordered_on", "발주일", "", None, False, "L0"),
    (
        "sample_purchase_order",
        "amount_krw",
        "금액",
        "부가세를 뺀 금액입니다. 비어 있으면 아직 정하지 않았다는 뜻입니다.",
        "KRW",
        False,
        "L0",
    ),
    ("sample_purchase_order", "is_canceled", "취소 여부", "", None, False, "L0"),
]

_SUPPLIERS = [
    (1, "가나상사(예시)", "김예시"),
    (2, "다라물산(예시)", "이보기"),
    (3, "마바산업(예시)", None),
]


def _orders() -> list[tuple[str, int, date, Decimal | None, bool]]:
    return [
        (
            f"PO-{n:04d}",
            n % len(_SUPPLIERS) + 1,
            date(2026, 11, 1) + timedelta(days=n % 30),
            None if n % 13 == 0 else Decimal(n * 12500),
            n % 9 == 0,
        )
        for n in range(1, 41)
    ]


def insert(conn: psycopg.Connection) -> bool:
    """넣었으면 True, 이미 있으면 False. 모두 들어가거나 하나도 들어가지 않는다."""
    with conn.transaction():
        # 둘이 동시에 넣으려 하면 하나는 기다렸다가 "이미 있음"을 본다.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('automaticdb.sample'))")
        names = [entry[0] for entry in _TABLE_ENTRIES]
        found = conn.execute(
            "SELECT 1 FROM catalog.table_entry WHERE name = ANY(%s)", [names]
        ).fetchone()
        if found is not None:
            return False
        conn.execute(_TABLES)
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO business.sample_supplier VALUES (%s, %s, %s)", _SUPPLIERS
            )
            cursor.executemany(
                "INSERT INTO business.sample_purchase_order VALUES (%s, %s, %s, %s, %s)", _orders()
            )
            cursor.executemany(
                "INSERT INTO catalog.table_entry (name, label, row_meaning, description)"
                " VALUES (%s, %s, %s, %s)",
                _TABLE_ENTRIES,
            )
            cursor.executemany(
                """
                INSERT INTO catalog.column_entry (table_id, position, name, label, description,
                                                  unit, is_key, sensitivity, sensitivity_status)
                SELECT table_id, %s, %s, %s, %s, %s, %s, %s, 'confirmed'
                FROM catalog.table_entry WHERE name = %s
                """,
                [
                    (position, *entry[1:], entry[0])
                    for position, entry in enumerate(_COLUMN_ENTRIES, start=1)
                ],
            )
    conn.execute("ANALYZE business.sample_supplier, business.sample_purchase_order")
    return True


def command(layout: Layout) -> list[str]:
    """이 일을 할 프로세스의 명령."""
    return [sys.executable, "-m", "automaticdb.sample", str(layout.socket)]


def main() -> int:
    folder = Path(sys.argv[1])
    try:
        with psycopg.connect(
            host=str(folder), port=5432, dbname=DATABASE, user=WRITER_ROLE, autocommit=True
        ) as conn:
            added = insert(conn)
    except psycopg.OperationalError:
        print(
            "데이터베이스에 연결하지 못했습니다. 먼저 `automaticdb start`로 실행하세요.",
            file=sys.stderr,
        )
        return 1
    print("예시 데이터를 넣었습니다." if added else "예시 데이터가 이미 있습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
