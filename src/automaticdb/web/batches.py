"""프로그램이 토큰으로 자료를 넣는 주소."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Iterator
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from automaticdb.access.change import Strict
from automaticdb.access.permission import DATA_LOAD
from automaticdb.loading.announcement import Announcement, Sha256, describe_shape
from automaticdb.loading.lines import Body, Rows, UnreadableLines
from automaticdb.loading.sealing import PartBox
from automaticdb.web.caller import AnyCaller, Token, out_of_scope
from automaticdb.web.envelope import ApiError, describe, note, success
from automaticdb.web.invalid import explain
from automaticdb.web.pieces import (
    Sender,
    announce,
    answer_for,
    finish,
    read_piece,
    refresh_counts,
    take,
    unreadable_rows,
)
from automaticdb.web.services import services
from automaticdb.web.staging import busy, conflict, hold_run, invalid, read_body

router = APIRouter(prefix="/v1/batches", tags=["프로그램이 넣는 자료"])

_log = logging.getLogger("uvicorn.error")

_MOST_PIECES = 100
_MOST_PARTS = 1000
#: 끝내지 않은 조각의 덩어리를 모두 더해 이만큼까지 둔다. 디스크를 채우지 못하게 한다.
_MOST_HELD = 10 * 1024 * 1024 * 1024
#: 본문 하나를 받는 데에 이만큼까지 기다린다. 그동안 다른 프로그램이 기다린다.
_SLOWEST = 300
_SPLIT = "조각을 줄이거나, 큰 조각은 POST /v1/batches 로 알리고 나누어 보내세요."

#: 큰 본문을 여럿이 함께 읽으면 메모리가 모자랄 수 있다. 워커마다 하나씩 읽는다.
_one_body = asyncio.Semaphore(1)

BatchId = Annotated[int, Path(ge=1, le=2**63 - 1)]


async def identify_sender(request: Request, caller: AnyCaller) -> Sender:
    if not isinstance(caller, Token):
        raise out_of_scope("넣기 전용 토큰으로만 부를 수 있습니다.", "파일은 화면에서 올리세요.")
    caller.require(DATA_LOAD)
    async with services(request).state.connection() as conn:
        cursor = await conn.execute(
            "SELECT name FROM access.api_token_target WHERE token_id = %s", [caller.token_id]
        )
        return Sender(caller, frozenset(row[0] for row in await cursor.fetchall()))


LoadToken = Annotated[Sender, Depends(identify_sender)]


def _answer(request: Request, sender: Sender, data: Any, more: bool = False) -> JSONResponse:
    notes = []
    if sender.token.ends_soon is not None:
        notes.append(
            note(
                "token_expiring",
                f"이 토큰은 {sender.token.ends_soon.isoformat()}에 기한이 끝납니다. "
                "화면에서 새로 발급하세요.",
            )
        )
    if more:
        notes.append(
            note(
                "too_many_pieces",
                f"한 번에 {_MOST_PIECES}개까지 받습니다. 답에 없는 조각은 다시 보내세요.",
            )
        )
    return success(request.state.request_id, data, notes)


async def _receive(request: Request) -> bytes:
    try:
        async with asyncio.timeout(_SLOWEST):
            return await read_body(request, _SPLIT)
    except TimeoutError as error:
        raise ApiError(
            "unavailable",
            f"본문이 {_SLOWEST // 60}분 안에 다 오지 않았습니다.",
            where=None,
            what_to_do="잠시 뒤에 다시 보내세요. 되풀이되면 더 작게 나누어 보내세요.",
            retry="later",
        ) from error


def _gzipped(request: Request) -> bool:
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("gzip", "identity"):
        raise invalid("모르는 압축입니다.", "gzip으로 압축하거나 압축하지 말고 보내세요.")
    return encoding == "gzip"


def _read_announcement(line: bytes) -> Announcement:
    try:
        return Announcement.model_validate_json(line)
    except ValidationError as error:
        first = error.errors()[0]
        raise explain(first, first["loc"]) from error


def _known_failure(error: psycopg.Error) -> ApiError | None:
    """DB의 오류 가운데 까닭을 아는 것."""
    if isinstance(
        error,
        (
            psycopg.errors.LockNotAvailable,
            psycopg.errors.DeadlockDetected,
            # 잠그기 전에 표나 컬럼의 이름이 바뀌었다.
            psycopg.errors.UndefinedTable,
            psycopg.errors.UndefinedColumn,
        ),
    ):
        return busy()
    if isinstance(error, psycopg.errors.QueryCanceled):
        return ApiError(
            "unavailable",
            "넣는 데에 너무 오래 걸려 그만두었습니다.",
            where=None,
            what_to_do="서버가 덜 바쁠 때 다시 보내거나, 조각을 더 작게 나누세요.",
            retry="later",
        )
    if isinstance(error, psycopg.errors.ProgramLimitExceeded):
        return invalid(
            "DB의 한 행이나 키가 담을 수 있는 크기를 넘는 행이 있습니다.",
            "키로 쓰는 값을 줄이거나, 컬럼을 나누어 두 표로 보내세요.",
            "rows",
        )
    return None


@router.post(
    "/pieces",
    summary="조각을 알림과 행을 함께 적어 보낸다. 보통은 이것만 쓰면 된다",
    openapi_extra={"requestBody": {"content": {"application/x-ndjson": {}}, "required": True}},
)
async def send_pieces(request: Request, sender: LoadToken) -> JSONResponse:
    gzipped = _gzipped(request)
    async with _one_body:
        body = Body(await _receive(request), gzipped=gzipped)
        async with services(request).loader.connection() as conn:
            answers, more = await _take_all(conn, sender, body, request.state.request_id)
            if not conn.closed:
                await refresh_counts(conn, answers)
    return _answer(request, sender, {"pieces": answers}, more)


async def _take_all(
    conn: psycopg.AsyncConnection, sender: Sender, body: Body, request_id: str
) -> tuple[list[dict[str, Any]], bool]:
    """조각을 차례로 넣는다. 하나가 틀려도 다음 것은 이어서 한다.

    잠시 뒤에 다시 보내야 하는 것이 나오면 거기서 멈춘다. 다음 것도 그럴 때가 많고, 그동안 다른
    프로그램이 기다린다.
    """
    answers: list[dict[str, Any]] = []
    while True:
        try:
            line = await asyncio.to_thread(body.next)
        except UnreadableLines as error:
            if answers:
                return answers, False
            raise unreadable_rows(error) from error
        if line is None:
            break
        if len(answers) == _MOST_PIECES:
            return answers, True
        if not line.startswith(b"{"):
            raise invalid("첫 줄이 조각의 알림이 아닙니다.", "행의 앞에 알림을 한 줄로 적으세요.")
        rows = Rows([body])
        answer, go_on = await _take_one(conn, sender, line, rows, request_id)
        answers.append({"index": len(answers), **answer})
        if not go_on or conn.closed:
            return answers, False
        try:
            await asyncio.to_thread(rows.skip)
        except UnreadableLines:
            return answers, False
    if not answers:
        raise invalid("보낸 조각이 없습니다.", "알림을 한 줄로 적고 그 아래에 행을 적으세요.")
    return answers, False


async def _take_one(
    conn: psycopg.AsyncConnection, sender: Sender, line: bytes, rows: Rows, request_id: str
) -> tuple[dict[str, Any], bool]:
    """조각 하나의 답과, 다음 것을 이어서 해도 되는가."""
    named: dict[str, Any] = {"run_id": None, "piece_no": None}
    try:
        told = _read_announcement(line)
        named = {"run_id": told.source.run_id, "piece_no": told.source.piece_no}
        return await take(conn, sender, told, rows), True
    except Exception as error:
        reason = _explain(error, request_id)
        return {**named, "error": describe(reason)}, reason.retry != "later"


def _explain(error: Exception, request_id: str) -> ApiError:
    if isinstance(error, ApiError):
        return error
    if isinstance(error, psycopg.Error):
        known = _known_failure(error)
        if known is not None:
            return known
        if isinstance(error, psycopg.OperationalError):
            return ApiError(
                "unavailable",
                "DB가 답하지 않습니다.",
                where=None,
                what_to_do="잠시 뒤에 다시 보내세요.",
                retry="later",
            )
    return _unexpected(error, request_id)


def _unexpected(error: Exception, request_id: str) -> ApiError:
    # 오류의 문구에는 데이터의 값이 섞일 수 있다. 종류만 남긴다.
    _log.error("%s: %s", request_id, type(error).__qualname__)
    return ApiError(
        "internal_error",
        "처리하지 못했습니다.",
        where=None,
        what_to_do="request_id와 함께 서버의 기록을 확인하세요.",
        retry="no",
    )


@router.post(
    "",
    summary="나누어 보낼 큰 조각 하나를 알린다",
    openapi_extra={
        "requestBody": {
            "content": {"application/json": {"schema": describe_shape()}},
            "required": True,
        }
    },
)
async def open_batch(request: Request, sender: LoadToken) -> JSONResponse:
    told = _read_announcement(await _receive(request))
    try:
        async with services(request).loader.connection() as conn:
            answer = await announce(conn, sender, told)
    except psycopg.Error as error:
        raise _known_failure(error) or error from error
    return _answer(request, sender, {"index": 0, **answer})


@router.put(
    "/{batch_id}/parts/{part_no}",
    summary="알린 조각의 행을 나누어 보낸다. 같은 번호를 다시 보내면 뒤의 것으로 바뀐다",
    openapi_extra={"requestBody": {"content": {"application/x-ndjson": {}}, "required": True}},
)
async def send_part(
    request: Request,
    sender: LoadToken,
    batch_id: BatchId,
    part_no: Annotated[int, Path(ge=1, le=_MOST_PARTS)],
    sha256: Annotated[Sha256, Query()],
) -> JSONResponse:
    gzipped = _gzipped(request)
    async with _one_body:
        body = await _receive(request)
        digest = await asyncio.to_thread(lambda: hashlib.sha256(body).hexdigest())
        if digest != sha256:
            raise invalid("받은 본문의 해시가 다릅니다.", "같은 덩어리를 다시 보내세요.", "sha256")
        box = PartBox(sender.token.part_key, batch_id, part_no)
        body = await asyncio.to_thread(box.close, body)
        try:
            async with services(request).loader.connection() as conn, conn.transaction():
                batch = await read_piece(conn, sender, batch_id, lock=True)
                if batch["status"] != "open":
                    raise _not_open()
                await conn.execute(
                    """
                    INSERT INTO load.part (batch_id, part_no, token_id, gzipped, body)
                    VALUES (%s, %s, %s, %s, %b)
                    ON CONFLICT (batch_id, part_no) DO UPDATE SET token_id = excluded.token_id,
                        gzipped = excluded.gzipped, body = excluded.body
                    """,
                    [batch_id, part_no, sender.token.token_id, gzipped, body],
                )
                cursor = await conn.execute("SELECT sum(octet_length(body)) FROM load.part")
                if ((await cursor.fetchone()) or (0,))[0] > _MOST_HELD:
                    raise ApiError(
                        "unavailable",
                        "끝내지 않은 조각의 덩어리가 너무 많이 쌓였습니다.",
                        where=None,
                        what_to_do="앞에 알린 조각을 먼저 끝내세요. 끝내지 않은 것은 하루 뒤에 "
                        "지워집니다.",
                        retry="later",
                    )
                answer = await answer_for(conn, sender, batch)
        except psycopg.Error as error:
            raise _known_failure(error) or error from error
    return _answer(request, sender, {"index": 0, **answer})


def _not_open() -> ApiError:
    return conflict(
        "행을 기다리는 조각이 아닙니다.",
        "GET /v1/batches/{batch_id} 로 상태를 보고, 다시 보내려면 알리는 것부터 하세요.",
        "batch_id",
    )


class Finish(Strict):
    #: 보낸 덩어리의 수.
    parts: Annotated[int, Field(ge=0, le=_MOST_PARTS)]


@router.post("/{batch_id}/finish", summary="다 보냈다고 알린다. 검사하고 넣은 뒤에 답한다")
async def finish_batch(
    request: Request, sender: LoadToken, batch_id: BatchId, body: Finish
) -> JSONResponse:
    pool = services(request).loader
    loop = asyncio.get_running_loop()

    # 행을 넣는 연결은 그동안 다른 일을 하지 못한다. 덩어리는 다른 연결로 읽는다.
    async with _one_body, pool.connection() as side, pool.connection() as conn:

        async def read_part(part_no: int) -> Body:
            cursor = await side.execute(
                "SELECT body, gzipped FROM load.part"
                " WHERE batch_id = %s AND part_no = %s AND token_id = %s",
                [batch_id, part_no, sender.token.token_id],
                binary=True,
            )
            row = await cursor.fetchone()
            if row is None:
                return Body(b"", gzipped=False)
            box = PartBox(sender.token.part_key, batch_id, part_no)
            return Body(await asyncio.to_thread(box.open, row[0]), gzipped=row[1])

        def bodies() -> Iterator[Body]:
            for part_no in range(1, body.parts + 1):
                yield asyncio.run_coroutine_threadsafe(read_part(part_no), loop).result()

        try:
            async with conn.transaction():
                batch = await read_piece(conn, sender, batch_id)
                await hold_run(conn, batch["service"], batch["run_id"])
                batch = await read_piece(conn, sender, batch_id, lock=True)
                if batch["status"] == "open":
                    received = (await answer_for(conn, sender, batch))["received_parts"]
                    if received != list(range(1, body.parts + 1)):
                        raise conflict(
                            "보냈다고 한 덩어리의 수와 받은 것이 다릅니다.",
                            "GET /v1/batches/{batch_id} 의 received_parts를 보고 빠진 것을 "
                            "보내세요.",
                            "parts",
                        )
                    answer = await finish(conn, sender, batch, Rows(bodies()))
                else:
                    # 답이 끊겨 다시 부른 것이다. 처음의 답을 돌려준다.
                    answer = await answer_for(conn, sender, batch)
        except psycopg.Error as error:
            raise _known_failure(error) or error from error
        await refresh_counts(conn, [answer])
    return _answer(request, sender, {"index": 0, **answer})


@router.get("/{batch_id}", summary="알린 조각의 상태와 결과")
async def read_batch(request: Request, sender: LoadToken, batch_id: BatchId) -> JSONResponse:
    async with services(request).loader.connection() as conn:
        answer = await answer_for(conn, sender, await read_piece(conn, sender, batch_id))
    return _answer(request, sender, {"index": 0, **answer})
