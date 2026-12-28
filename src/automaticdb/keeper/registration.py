"""기기를 등록한다."""

from __future__ import annotations

import secrets
import uuid
from typing import Any

import psycopg

from automaticdb.access import limits
from automaticdb.access.job import BeginRegistration, FinishRegistration
from automaticdb.access.passkey import (
    InvalidPasskey,
    Known,
    NewDevice,
    Site,
    registration_options,
    verify_registration,
)
from automaticdb.keeper.database import Refusal, fetch_one, has_person, record


def open_registration(
    conn: psycopg.Connection,
    site: Site,
    *,
    code_hash: bytes | None,
    account_id: int | None,
    handle: bytes,
    name: str,
    label: str,
) -> dict[str, Any]:
    """기기에 물을 것을 만들고, 답이 오면 맞대어 볼 것을 적어 둔다."""
    registration_id, challenge = uuid.uuid4(), secrets.token_bytes(32)
    conn.execute(
        """
        INSERT INTO access.registration
            (registration_id, code_hash, account_id, handle, name, label, challenge, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, now() + %s)
        """,
        [
            registration_id,
            code_hash,
            account_id,
            handle,
            name,
            label,
            challenge,
            limits.REGISTRATION_ANSWER,
        ],
    )
    # 같은 곳에 또 등록하면 앞의 패스키가 말없이 없어질 수 있어, 등록한 것을 모두 알려 막게 한다.
    # 되살릴 때는 예전 기기를 모두 지우므로 뺀다. 넣으면 같은 기기로 되살릴 수 없다.
    registered = [] if code_hash else registered_devices(conn, site, account_id)
    options = registration_options(
        site, handle=handle, name=name, challenge=challenge, registered=registered
    )
    return {"registration_id": str(registration_id), "name": name, "options": options}


def registered_devices(conn: psycopg.Connection, site: Site, account_id: int | None) -> list[Known]:
    """등록한 기기 모두. 지금은 쓸 수 없는 것도 든다."""
    rows = conn.execute(
        "SELECT credential_id, transports FROM access.device WHERE account_id = %s AND rp_id = %s",
        [account_id, site.rp_id],
    ).fetchall()
    return [Known(*row) for row in rows]


def usable_devices(conn: psycopg.Connection, site: Site, account_id: int) -> list[Known]:
    rows = conn.execute(
        "SELECT credential_id, transports FROM access.usable_device"
        " WHERE account_id = %s AND rp_id = %s",
        [account_id, site.rp_id],
    ).fetchall()
    return [Known(*row) for row in rows]


def begin(conn: psycopg.Connection, site: Site, job: BeginRegistration) -> dict[str, Any]:
    code_hash = bytes.fromhex(job.code_hash)
    found = conn.execute(
        """
        SELECT i.recovers, a.handle, a.name
        FROM access.invitation i LEFT JOIN access.account a ON a.account_id = i.recovers
        WHERE i.code_hash = %s AND i.expires_at > now()
        """,
        [code_hash],
    ).fetchone()
    if found is None:
        raise Refusal("code_not_valid")
    recovers, handle, name = found
    if recovers is None:
        if has_person(conn):
            raise Refusal("code_not_valid")
        if job.name is None:
            raise Refusal("name_needed")
        handle, name = secrets.token_bytes(32), job.name
    return {
        **open_registration(
            conn,
            site,
            code_hash=code_hash,
            account_id=recovers,
            handle=handle,
            name=name,
            label=job.label,
        ),
        "recovers": recovers is not None,
    }


def finish(conn: psycopg.Connection, site: Site, job: FinishRegistration) -> dict[str, Any]:
    # 맞든 틀리든 한 번만 쓴다. 뒤에서 거절해도 이 줄은 되돌리지 않는다.
    found = conn.execute(
        """
        DELETE FROM access.registration
        WHERE registration_id = %s AND expires_at > now()
          AND (CASE WHEN %s::bigint IS NULL THEN code_hash IS NOT NULL
                    ELSE code_hash IS NULL AND account_id = %s END)
        RETURNING code_hash, account_id, handle, name, label, challenge
        """,
        [job.registration_id, job.account_id, job.account_id],
    ).fetchone()
    if found is None:
        raise Refusal("expired")
    code_hash, account_id, handle, name, label, challenge = found
    try:
        device = verify_registration(site, challenge, job.credential)
    except InvalidPasskey as error:
        raise Refusal("device_not_verified") from error
    with conn.transaction():
        if code_hash is None:
            return _add_device(conn, site, account_id, device, label)
        return _use_code(conn, site, code_hash, handle, name, device, label)


def _use_code(
    conn: psycopg.Connection,
    site: Site,
    code_hash: bytes,
    handle: bytes,
    name: str,
    device: NewDevice,
    label: str,
) -> dict[str, Any]:
    used = conn.execute(
        "DELETE FROM access.invitation WHERE code_hash = %s AND expires_at > now()"
        " RETURNING recovers, allows_synced",
        [code_hash],
    ).fetchone()
    if used is None:
        raise Refusal("code_not_valid")
    account_id, allows_synced = used
    if account_id is None:
        if has_person(conn):
            raise Refusal("code_not_valid")
        (account_id,) = fetch_one(
            conn,
            "INSERT INTO access.account (handle, name, role) VALUES (%s, %s, 'admin')"
            " RETURNING account_id",
            [handle, name],
        )
        record(
            conn,
            None,
            "account.create",
            {"account_id": account_id, "name": name, "role": "admin"},
            f"첫 관리자를 등록했습니다: {name}",
        )
    else:
        if device.synced and refuses_synced(conn):
            if not allows_synced:
                raise Refusal("synced_device_in_recovery")
            set_synced_devices(conn, None, "allowed")
        # 잃어버린 기기로 켜 둔 로그인, 하던 등록과 변경, 발급한 토큰도 함께 끊는다.
        conn.execute("DELETE FROM access.device WHERE account_id = %s", [account_id])
        conn.execute("DELETE FROM access.registration WHERE account_id = %s", [account_id])
        conn.execute("DELETE FROM access.confirmation WHERE account_id = %s", [account_id])
        conn.execute(
            "SELECT access.stop_tokens("
            "ARRAY(SELECT token_id FROM access.api_token WHERE account_id = %s), NULL)",
            [account_id],
        )
        record(
            conn,
            None,
            "account.recover",
            {"account_id": account_id},
            f"계정을 복구했습니다: {name}. 기존 패스키, 로그인, 토큰은 모두 해제했습니다.",
        )
    return _add_device(conn, site, account_id, device, label)


def refuses_synced(conn: psycopg.Connection) -> bool:
    """여러 기기로 동기화되는 패스키를 막아 두었는가."""
    (synced,) = fetch_one(conn, "SELECT synced_devices FROM access.login_policy", [])
    return bool(synced == "restricted")


def set_synced_devices(conn: psycopg.Connection, account_id: int | None, value: str) -> None:
    """여러 기기로 동기화되는 패스키를 받을지 정한다."""
    # 이미 그 값이면 바꾼 때를 새로 적지 않는다. 적으면 남은 날이 다시 늘어난다.
    conn.execute(
        "UPDATE access.login_policy SET synced_devices = %s, changed_at = now()"
        " WHERE synced_devices <> %s",
        [value, value],
    )
    told = "허용했습니다" if value == "allowed" else "차단했습니다"
    record(
        conn,
        account_id,
        "login_policy.set",
        {"synced_devices": value},
        f"동기화되는 패스키를 {told}.",
    )


def _add_device(
    conn: psycopg.Connection, site: Site, account_id: int, device: NewDevice, label: str
) -> dict[str, Any]:
    active, count = fetch_one(
        conn,
        """
        SELECT a.active, (SELECT count(*) FROM access.device d WHERE d.account_id = a.account_id)
        FROM access.account a WHERE a.account_id = %s
        """,
        [account_id],
    )
    if not active:
        raise Refusal("not_allowed")
    if count >= limits.MOST_DEVICES:
        raise Refusal("too_many_devices")
    if device.synced and refuses_synced(conn):
        raise Refusal("synced_device")
    row = conn.execute(
        """
        INSERT INTO access.device
            (account_id, credential_id, public_key, rp_id, transports, label, synced, sign_count)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (credential_id) DO NOTHING
        RETURNING device_id
        """,
        [
            account_id,
            device.credential_id,
            device.public_key,
            site.rp_id,
            device.transports,
            label,
            device.synced,
            device.sign_count,
        ],
    ).fetchone()
    if row is None:
        raise Refusal("already_registered")
    record(
        conn,
        account_id,
        "device.add",
        {"device_id": row[0], "label": label, "synced": device.synced},
        f"패스키를 등록했습니다: {label}",
    )
    return {"account_id": account_id, "device_id": row[0], "synced": device.synced}
