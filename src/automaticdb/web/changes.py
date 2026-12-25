"""사람이 업무 표를 바꾸는 일과 그 기록. 숨기기와 지우기는 기기로 다시 확인하는 쪽에 있다."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row

from automaticdb.access import limits
from automaticdb.access.job import ChangeSchema
from automaticdb.access.permission import DATA_READ, SCHEMA_APPROVE
from automaticdb.loading.plan import SchemaChange
from automaticdb.web.caller import LoggedIn
from automaticdb.web.envelope import success
from automaticdb.web.jobs import hand_over
from automaticdb.web.services import services

router = APIRouter(prefix="/v1", tags=["표 바꾸기"])

_LISTED = 200


async def _rows(request: Request, statement: str, values: list[Any]) -> list[dict[str, Any]]:
    async with (
        services(request).loader.connection() as conn,
        conn.cursor(row_factory=dict_row) as cursor,
    ):
        await cursor.execute(statement.encode(), values)
        return [
            {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}
            for row in await cursor.fetchall()
        ]


@router.post("/changes", summary="업무 표를 바꾼다")
async def change(request: Request, person: LoggedIn, body: SchemaChange) -> JSONResponse:
    person.require(SCHEMA_APPROVE)
    job = ChangeSchema(account_id=person.account_id, change=body)
    done = await hand_over(services(request).state, job, limits.SCHEMA_WAIT)
    return success(request.state.request_id, {"action": body.action, **done})


@router.get("/changes", summary="업무 표를 바꾼 기록")
async def list_changes(
    request: Request, person: LoggedIn, table: Annotated[str | None, Query(max_length=63)] = None
) -> JSONResponse:
    person.require(DATA_READ)
    rows = await _rows(
        request,
        """
        SELECT h.change_id, h.at, a.name AS by, h.table_name AS table, h.what, h.detail
        FROM catalog.change_history h JOIN access.account a USING (account_id)
        WHERE %s::text IS NULL OR h.table_name = %s
        ORDER BY h.change_id DESC LIMIT %s
        """,
        [table, table, _LISTED],
    )
    return success(request.state.request_id, {"changes": rows})


@router.get("/hidden", summary="숨긴 표와 컬럼")
async def list_hidden(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(SCHEMA_APPROVE)
    rows = await _rows(
        request,
        """
        SELECT t.name AS table, t.label AS table_label, NULL AS column, NULL AS column_label,
               t.hidden_at, t.hidden_at + interval '30 days' AS can_drop_at
        FROM catalog.table_entry t WHERE t.hidden_at IS NOT NULL
        UNION ALL
        SELECT t.name, t.label, e.name, e.label, e.hidden_at, e.hidden_at + interval '30 days'
        FROM catalog.column_entry e JOIN catalog.table_entry t USING (table_id)
        WHERE e.hidden_at IS NOT NULL AND t.hidden_at IS NULL
        ORDER BY hidden_at DESC
        """,
        [],
    )
    return success(request.state.request_id, {"hidden": rows})


@router.get("/number-systems", summary="사람을 가리키는 번호의 체계")
async def list_number_systems(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(SCHEMA_APPROVE)
    rows = await _rows(
        request,
        """
        SELECT s.system_id, s.label, ARRAY(
            SELECT t.label || '.' || e.label
            FROM catalog.column_entry e JOIN catalog.table_entry t USING (table_id)
            WHERE e.number_system = s.system_id ORDER BY 1
        ) AS used_by
        FROM catalog.number_system s ORDER BY s.created_at
        """,
        [],
    )
    return success(request.state.request_id, {"number_systems": rows})


@router.get("/number-key", summary="가린 번호를 여는 열쇠의 상태")
async def read_number_key(request: Request, person: LoggedIn) -> JSONResponse:
    person.require(SCHEMA_APPROVE)
    rows = await _rows(
        request,
        """
        SELECT key_id, created_at, available, shown_at,
               EXISTS (SELECT 1 FROM load.batch_key) AS in_use
        FROM load.number_key ORDER BY created_at DESC LIMIT 1
        """,
        [],
    )
    return success(request.state.request_id, {"number_key": rows[0] if rows else None})
