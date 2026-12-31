"""기기로 다시 확인하고 나서 하는 변경.

확인은 적어 둔 변경 하나에만 묶이고 한 번만 쓴다. 기기의 서명은 이쪽이 직접 보고, 권한은 적어 둘
때와 할 때 두 번 본다.
"""

from __future__ import annotations

import secrets
import uuid
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from automaticdb.access import limits, passkey
from automaticdb.access.change import (
    AddDevice,
    Change,
    GoBackExtension,
    HideOrDrop,
    InstallExtension,
    IssueToken,
    RemoveDevice,
    RemoveExtension,
    RevealNumbers,
    SetChangeDevices,
    SetLoginPolicy,
    read_change,
)
from automaticdb.access.job import ConfirmChange, ProposeChange
from automaticdb.access.passkey import InvalidPasskey, Site
from automaticdb.access.permission import (
    NUMBER_REVEAL,
    ROLES,
    SCHEMA_APPROVE,
    SETTINGS_MANAGE,
    TOKEN_ISSUE,
)
from automaticdb.keeper import change_devices, extensions, reveal, schema
from automaticdb.keeper.database import Refusal, fetch_one, record
from automaticdb.keeper.registration import (
    open_registration,
    set_synced_devices,
    usable_devices,
)

#: 변경마다 있어야 하는 권한. 자기 기기는 누구나 다룬다.
_NEEDS = {
    IssueToken: TOKEN_ISSUE,
    SetLoginPolicy: SETTINGS_MANAGE,
    SetChangeDevices: SETTINGS_MANAGE,
    HideOrDrop: SCHEMA_APPROVE,
    RevealNumbers: NUMBER_REVEAL,
    InstallExtension: SETTINGS_MANAGE,
    GoBackExtension: SETTINGS_MANAGE,
    RemoveExtension: SETTINGS_MANAGE,
}
#: 정한 수보다 기기가 적어도 하는 것. 바꾸는 것이 없거나, 자기 기기를 더하고 지우는 일이다.
#: 여럿을 함께 잃은 사람이 잃은 기기를 모두 지울 수 있어야 한다. 마지막 하나는 따로 지킨다.
_ANY_DEVICES = (AddDevice, RemoveDevice, RevealNumbers)


def propose(conn: psycopg.Connection, site: Site, job: ProposeChange) -> dict[str, Any]:
    _check(conn, job.account_id, job.change)
    confirmation_id, challenge = uuid.uuid4(), secrets.token_bytes(32)
    conn.execute(
        """
        INSERT INTO access.confirmation
            (confirmation_id, account_id, change, challenge, expires_at)
        VALUES (%s, %s, %s, %s, now() + %s)
        """,
        [
            confirmation_id,
            job.account_id,
            Jsonb(job.change.model_dump()),
            challenge,
            limits.CONFIRMATION_ANSWER,
        ],
    )
    return {
        "confirmation_id": str(confirmation_id),
        "options": passkey.assertion_options(
            site, challenge, usable_devices(conn, site, job.account_id)
        ),
    }


def confirm(
    conn: psycopg.Connection, site: Site, keys: Path, order: str, job: ConfirmChange
) -> dict[str, Any]:
    # 맞든 틀리든 한 번만 쓴다. 뒤에서 거절해도 이 줄은 되돌리지 않는다.
    found = conn.execute(
        "DELETE FROM access.confirmation"
        " WHERE confirmation_id = %s AND account_id = %s AND expires_at > now()"
        " RETURNING change, challenge",
        [job.confirmation_id, job.account_id],
    ).fetchone()
    if found is None:
        raise Refusal("expired")
    change, challenge = read_change.validate_python(found[0]), found[1]
    _verify(conn, site, job, challenge)
    with conn.transaction():
        _check(conn, job.account_id, change)
        return {"action": change.action, **_apply(conn, site, keys, order, job, change)}


def _verify(conn: psycopg.Connection, site: Site, job: ConfirmChange, challenge: bytes) -> None:
    try:
        credential_id = passkey.credential_id(job.credential)
        device = conn.execute(
            "SELECT device_id, public_key, sign_count FROM access.usable_device"
            " WHERE credential_id = %s AND account_id = %s AND rp_id = %s",
            [credential_id, job.account_id, site.rp_id],
        ).fetchone()
        if device is None:
            raise InvalidPasskey
        device_id, public_key, sign_count = device
        counted = passkey.verify_assertion(
            site, challenge, job.credential, public_key=public_key, sign_count=sign_count
        )
    except InvalidPasskey as error:
        raise Refusal("device_not_verified") from error
    conn.execute(
        "UPDATE access.device SET sign_count = %s, last_used_at = now() WHERE device_id = %s",
        [counted, device_id],
    )


def _check(conn: psycopg.Connection, account_id: int, change: Change) -> None:
    """이 사람이 지금 이 변경을 할 수 있는가."""
    account = conn.execute(
        """
        SELECT role, (SELECT count(*) FROM access.usable_device d WHERE d.account_id = a.account_id)
        FROM access.account a WHERE account_id = %s AND active
        """,
        [account_id],
    ).fetchone()
    if account is None:
        raise Refusal("not_allowed")
    role, devices = account
    needed = _NEEDS.get(type(change))
    if needed is not None and needed not in ROLES[role]:
        raise Refusal("not_allowed")
    wanted = change_devices.needed(conn)
    if not isinstance(change, _ANY_DEVICES) and devices < wanted:
        raise Refusal("more_devices_needed", needed=wanted)
    if isinstance(change, RemoveDevice):
        _check_removal(conn, account_id, change.device_id)
    elif isinstance(change, IssueToken):
        _find_tables(conn, change)
    elif isinstance(change, HideOrDrop):
        schema.check_hide_or_drop(conn, change)
    elif isinstance(change, RevealNumbers):
        reveal.check(conn, change)
    elif isinstance(change, SetLoginPolicy) and change.synced_devices == "restricted":
        _check_fixed_devices(conn, account_id, wanted)
    elif isinstance(change, SetChangeDevices) and change.devices > wanted:
        _check_lasting_devices(conn, account_id, change.devices)


def _check_removal(conn: psycopg.Connection, account_id: int, device_id: int) -> None:
    found = conn.execute(
        "SELECT 1 FROM access.device WHERE account_id = %s AND device_id = %s",
        [account_id, device_id],
    ).fetchone()
    if found is None:
        raise Refusal("no_such_device")
    left = conn.execute(
        "SELECT 1 FROM access.usable_device"
        " WHERE account_id = %s AND device_id <> %s AND usable_until IS NULL LIMIT 1",
        [account_id, device_id],
    ).fetchone()
    if left is None:
        raise Refusal("last_device")


def _check_fixed_devices(conn: psycopg.Connection, account_id: int, wanted: int) -> None:
    """막고 14일이 지나도 변경에 필요한 수가 남아야 한다. 그래야 이 설정을 다시 바꿀 수 있다."""
    (count,) = fetch_one(
        conn,
        "SELECT count(*) FROM access.device WHERE account_id = %s AND NOT synced",
        [account_id],
    )
    if count < wanted:
        raise Refusal("fixed_devices_needed", needed=wanted)


def _check_lasting_devices(conn: psycopg.Connection, account_id: int, wanted: int) -> None:
    """올린 뒤에도 스스로 되돌릴 수 있어야 한다. 곧 못 쓰게 될 기기는 세지 않는다."""
    (count,) = fetch_one(
        conn,
        "SELECT count(*) FROM access.usable_device WHERE account_id = %s AND usable_until IS NULL",
        [account_id],
    )
    if count < wanted:
        raise Refusal("lasting_devices_needed", needed=wanted)


def _find_tables(conn: psycopg.Connection, change: IssueToken) -> list[int]:
    if change.loads:
        # 처음 보낼 자료의 표는 아직 없다. 이름만 적어 두고, 넣기 전에 사람이 확정한다.
        return []
    rows = conn.execute(
        "SELECT table_id FROM catalog.table_entry WHERE name = ANY (%s)", [change.tables]
    ).fetchall()
    if len(rows) != len(change.tables):
        raise Refusal("no_such_table")
    return [row[0] for row in rows]


def _apply(
    conn: psycopg.Connection,
    site: Site,
    keys: Path,
    order: str,
    job: ConfirmChange,
    change: Change,
) -> dict[str, Any]:
    if isinstance(change, AddDevice):
        handle, name = fetch_one(
            conn, "SELECT handle, name FROM access.account WHERE account_id = %s", [job.account_id]
        )
        return open_registration(
            conn,
            site,
            code_hash=None,
            account_id=job.account_id,
            handle=handle,
            name=name,
            label=change.label,
        )
    if isinstance(change, RemoveDevice):
        return _remove_device(conn, job.account_id, change)
    if isinstance(change, IssueToken):
        return _issue_token(conn, job, change)
    if isinstance(change, HideOrDrop):
        return schema.hide_or_drop(conn, job.account_id, change)
    if isinstance(change, RevealNumbers):
        return reveal.reveal(conn, keys, job.account_id, change, job.answer_key)
    if isinstance(change, SetChangeDevices):
        change_devices.set_needed(conn, job.account_id, change.devices)
        return {"devices": change.devices}
    if isinstance(change, extensions.ExtensionChange):
        return extensions.apply(conn, order, job.account_id, change)
    set_synced_devices(conn, job.account_id, change.synced_devices)
    return {"synced_devices": change.synced_devices}


def _remove_device(
    conn: psycopg.Connection, account_id: int, change: RemoveDevice
) -> dict[str, Any]:
    (label,) = fetch_one(
        conn,
        "DELETE FROM access.device WHERE account_id = %s AND device_id = %s RETURNING label",
        [account_id, change.device_id],
    )
    record(
        conn,
        account_id,
        "device.remove",
        {"device_id": change.device_id, "label": label},
        f"패스키를 삭제했습니다: {label}",
    )
    return {"device_id": change.device_id}


def _issue_token(
    conn: psycopg.Connection, job: ConfirmChange, change: IssueToken
) -> dict[str, Any]:
    token_id, expires_at = fetch_one(
        conn,
        """
        INSERT INTO access.api_token (token_hash, account_id, label, abilities, all_tables,
                                      max_rows, calls_per_minute, calls_per_day, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(days => %s))
        RETURNING token_id, expires_at
        """,
        [
            bytes.fromhex(job.token_hash),
            job.account_id,
            change.label,
            change.abilities,
            change.all_tables,
            change.max_rows,
            change.calls_per_minute,
            change.calls_per_day,
            change.days,
        ],
    )
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO access.api_token_table (token_id, table_id) VALUES (%s, %s)",
            [(token_id, table_id) for table_id in _find_tables(conn, change)],
        )
        cursor.executemany(
            "INSERT INTO access.api_token_target (token_id, name) VALUES (%s, %s)",
            [(token_id, name) for name in change.tables if change.loads],
        )
    record(
        conn,
        job.account_id,
        "token.issue",
        {"token_id": token_id, **change.model_dump(exclude={"action"})},
        f"토큰을 발급했습니다: {change.label}",
    )
    return {"token_id": token_id, "expires_at": expires_at.isoformat()}
