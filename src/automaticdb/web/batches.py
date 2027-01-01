"""프로그램이 토큰으로 자료를 넣는 주소."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Iterator
from typing import Annotated, Any, TypeVar

import psycopg
from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from automaticdb.access.change import Strict
from automaticdb.access.permission import DATA_LOAD
from automaticdb.loading.announcement import Announcement, Sha256, describe_shape
from automaticdb.loading.description import Description
from automaticdb.loading.lines import Body, Rows, UnreadableLines
from automaticdb.loading.sealing import PartBox
from automaticdb.say import Say
from automaticdb.web.caller import AnyCaller, Token, out_of_scope
from automaticdb.web.described import keep_description
from automaticdb.web.envelope import ApiError, Note, describe, success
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
from automaticdb.web.staging import (
    MOST_BYTES,
    busy,
    conflict,
    hold_run,
    invalid,
    read_body,
)

router = APIRouter(prefix="/v1/batches", tags=["프로그램이 넣는 자료"])

_log = logging.getLogger("uvicorn.error")

_MOST_PIECES = 100
_MOST_PARTS = 1000
#: 끝내지 않은 조각의 덩어리를 모두 더해 이만큼까지 둔다. 디스크를 채우지 못하게 한다.
_MOST_HELD = 10 * 1024 * 1024 * 1024
#: 데이터의 이름과 뜻은 글뿐이라 크지 않다.
_MOST_DESCRIBED = 5 * 1024 * 1024
#: 본문 하나를 받는 데에 이만큼까지 기다린다. 그동안 다른 프로그램이 기다린다.
_SLOWEST = 300
_SPLIT = Say(
    "한 번에 보내는 양을 줄이거나, 큰 데이터는 POST /v1/batches로 먼저 알린 뒤 나누어 보내세요.",
    "Send less at a time, or announce large data with POST /v1/batches and send it in parts.",
)
_FEWER = Say("데이터를 나누어 여러 번 보내세요.", "Send fewer datasets at a time.")

#: 큰 본문을 여럿이 함께 읽으면 메모리가 모자랄 수 있다. 워커마다 하나씩 읽는다.
_one_body = asyncio.Semaphore(1)

BatchId = Annotated[int, Path(ge=1, le=2**63 - 1)]


async def identify_sender(request: Request, caller: AnyCaller) -> Sender:
    if not isinstance(caller, Token):
        raise out_of_scope(
            Say(
                "쓰기 전용 토큰으로만 호출할 수 있습니다.", "Only a write-only token can call this."
            ),
            Say(
                "파일은 화면의 '파일 가져오기'에서 올리세요.",
                "To upload a file, use Import on the screen.",
            ),
        )
    caller.require(DATA_LOAD)
    async with services(request).state.connection() as conn:
        cursor = await conn.execute(
            "SELECT name FROM access.api_token_target WHERE token_id = %s", [caller.token_id]
        )
        return Sender(caller, frozenset(row[0] for row in await cursor.fetchall()))


LoadToken = Annotated[Sender, Depends(identify_sender)]


def _answer(
    request: Request, sender: Sender, data: dict[str, Any], more: bool = False
) -> JSONResponse:
    if any(one.get("state") == "waiting" for one in data.get("pieces", [data])):
        # 처음 보는 컬럼이 있을 수 있다.
        services(request).namer.wake()
    notes = []
    if sender.token.ends_soon is not None:
        notes.append(
            Note(
                "token_expiring",
                Say(
                    f"이 토큰은 {sender.token.ends_soon.isoformat()}에 만료됩니다. 화면에서 새 "
                    "토큰을 발급하세요.",
                    f"This token expires at {sender.token.ends_soon.isoformat()}. Issue a new one "
                    "on the screen.",
                ),
            )
        )
    if more:
        notes.append(
            Note(
                "too_many_pieces",
                Say(
                    f"한 번에 {_MOST_PIECES}개까지 받습니다. 응답에 없는 전송은 다시 보내세요.",
                    f"Up to {_MOST_PIECES} pieces are accepted at a time. Resend any that aren't "
                    "in the response.",
                ),
            )
        )
    return success(request.state.request_id, data, notes)


async def _receive(request: Request, what_to_do: Say = _SPLIT, most: int = MOST_BYTES) -> bytes:
    try:
        async with asyncio.timeout(_SLOWEST):
            return await read_body(request, what_to_do, most)
    except TimeoutError as error:
        raise ApiError(
            "unavailable",
            Say(
                f"본문이 {_SLOWEST // 60}분 안에 모두 도착하지 않았습니다.",
                f"The body didn't arrive in full within {_SLOWEST // 60} minutes.",
            ),
            where=None,
            what_to_do=Say(
                "잠시 뒤에 다시 보내세요. 계속되면 더 작게 나누어 보내세요.",
                "Try again shortly. If it keeps happening, send smaller parts.",
            ),
            retry="later",
        ) from error


def _gzipped(request: Request) -> bool:
    encoding = request.headers.get("content-encoding", "identity").strip().lower() or "identity"
    if encoding not in ("gzip", "identity"):
        raise invalid(
            Say("지원하지 않는 압축 형식입니다.", "This compression isn't supported."),
            Say(
                "gzip으로 압축하거나 압축하지 않고 보내세요.", "Use gzip, or send it uncompressed."
            ),
        )
    return encoding == "gzip"


_Told = TypeVar("_Told", Announcement, Description)


def _read(model: type[_Told], text: bytes) -> _Told:
    try:
        return model.model_validate_json(text)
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
            Say(
                "저장하는 데 시간이 너무 오래 걸려 중단했습니다.",
                "Saving took too long and was stopped.",
            ),
            where=None,
            what_to_do=Say(
                "서버가 덜 바쁠 때 다시 보내거나, 더 작게 나누어 보내세요.",
                "Try again when the server is less busy, or send smaller pieces.",
            ),
            retry="later",
        )
    if isinstance(error, psycopg.errors.ProgramLimitExceeded):
        return invalid(
            Say(
                "한 행이나 키에 저장할 수 있는 크기를 넘는 행이 있습니다.",
                "A row or its key is too large to store.",
            ),
            Say(
                "키로 쓰는 값을 줄이거나, 컬럼을 나누어 두 표로 보내세요.",
                "Use a shorter key, or split the columns into two tables.",
            ),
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
            raise invalid(
                Say("첫 줄이 전송 정보가 아닙니다.", "The first line isn't an announcement."),
                Say(
                    "행보다 먼저 전송 정보를 한 줄로 적으세요.",
                    "Put the announcement on one line before the rows.",
                ),
            )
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
        raise invalid(
            Say("보낸 데이터가 없습니다.", "Nothing was sent."),
            Say(
                "전송 정보를 한 줄로 적고, 그 아래에 행을 적으세요.",
                "Write the announcement on one line and the rows below it.",
            ),
        )
    return answers, False


async def _take_one(
    conn: psycopg.AsyncConnection, sender: Sender, line: bytes, rows: Rows, request_id: str
) -> tuple[dict[str, Any], bool]:
    """조각 하나의 답과, 다음 것을 이어서 해도 되는가."""
    named: dict[str, Any] = {"run_id": None, "piece_no": None}
    try:
        told = _read(Announcement, line)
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
                Say("데이터베이스가 응답하지 않습니다.", "The database isn't responding."),
                where=None,
                what_to_do=Say("잠시 뒤에 다시 보내세요.", "Try again shortly."),
                retry="later",
            )
    return _unexpected(error, request_id)


def _unexpected(error: Exception, request_id: str) -> ApiError:
    # 오류의 문구에는 데이터의 값이 섞일 수 있다. 종류만 남긴다.
    _log.error("%s: %s", request_id, type(error).__qualname__)
    return ApiError(
        "internal_error",
        Say("처리하지 못했습니다.", "Something went wrong on the server."),
        where=None,
        what_to_do=Say(
            "request_id로 서버의 기록을 확인하세요.", "Look up the request_id in the server log."
        ),
        retry="no",
    )


@router.post(
    "/datasets",
    summary="데이터의 이름과 뜻을 미리 알린다. 사람이 추가할 때 채워 둘 값이 된다",
    openapi_extra={
        "requestBody": {
            "content": {"application/json": {"schema": describe_shape(Description)}},
            "required": True,
        }
    },
)
async def describe_datasets(request: Request, sender: LoadToken) -> JSONResponse:
    told = _read(Description, await _receive(request, _FEWER, _MOST_DESCRIBED))
    try:
        async with services(request).loader.connection() as conn:
            await keep_description(conn, sender, told)
    except psycopg.Error as error:
        raise _known_failure(error) or error from error
    return _answer(request, sender, {"described": len(told.datasets)})


@router.post(
    "",
    summary="나누어 보낼 큰 조각 하나를 알린다",
    openapi_extra={
        "requestBody": {
            "content": {"application/json": {"schema": describe_shape(Announcement)}},
            "required": True,
        }
    },
)
async def open_batch(request: Request, sender: LoadToken) -> JSONResponse:
    told = _read(Announcement, await _receive(request))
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
            raise invalid(
                Say("받은 본문의 해시가 다릅니다.", "The body doesn't match its hash."),
                Say("같은 부분을 다시 보내세요.", "Send the same part again."),
                "sha256",
            )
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
                        Say(
                            "완료하지 않은 전송이 너무 많이 쌓였습니다.",
                            "Too many parts of unfinished pieces have piled up.",
                        ),
                        where=None,
                        what_to_do=Say(
                            "먼저 시작한 전송을 완료하세요. 완료하지 않은 전송은 하루 뒤에 "
                            "지워집니다.",
                            "Finish the earlier ones first. Unfinished ones are removed after a "
                            "day.",
                        ),
                        retry="later",
                    )
                answer = await answer_for(conn, sender, batch)
        except psycopg.Error as error:
            raise _known_failure(error) or error from error
    return _answer(request, sender, {"index": 0, **answer})


def _not_open() -> ApiError:
    return conflict(
        Say("행을 기다리는 전송이 아닙니다.", "This piece isn't waiting for rows."),
        Say(
            "GET /v1/batches/{batch_id}에서 상태를 확인하세요. 다시 보내려면 처음부터 새로 "
            "시작하세요.",
            "Check its status with GET /v1/batches/{batch_id}. To resend it, start over from the "
            "announcement.",
        ),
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
                            Say(
                                "보냈다고 알린 부분의 수와 받은 수가 다릅니다.",
                                "The number of parts received doesn't match the number announced.",
                            ),
                            Say(
                                "GET /v1/batches/{batch_id}의 received_parts를 확인하고 빠진 "
                                "부분을 보내세요.",
                                "Check received_parts in GET /v1/batches/{batch_id} and send the "
                                "missing parts.",
                            ),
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
