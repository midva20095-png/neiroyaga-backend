"""Архив переписки v2. Не создаёт таблицы и не включается сам.

SUPPORT_ARCHIVE_V2_ENABLED по умолчанию выключен.
Таблицы появляются только после отдельной миграции, которую этот модуль не запускает.
SUPPORT_ARCHIVE_V2_MEMORY=1 — только изолированный тест, не для Railway.
Секрет гостя в базе хранится хэшем. Старый user_xxx историю не открывает.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import uuid
from datetime import datetime, timezone

MAX_TEXT = 3000
PAGE = 40


def enabled() -> bool:
    return os.getenv("SUPPORT_ARCHIVE_V2_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def memory_mode() -> bool:
    return os.getenv("SUPPORT_ARCHIVE_V2_MEMORY", "").strip().lower() in {"1", "true", "yes", "on"}


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def new_guest():
    session_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    return {"session_id": session_id, "secret": secret, "secret_hash": hash_secret(secret)}


def secret_matches(secret: str, secret_hash: str) -> bool:
    if not secret or not secret_hash:
        return False
    return hmac.compare_digest(hash_secret(secret), secret_hash)


def parse_guest_header(header: str):
    header = (header or "").strip()
    if not header.lower().startswith("guest "):
        return "", ""
    token = header[6:].strip()
    if "." not in token:
        return "", ""
    session_id, secret = token.split(".", 1)
    if not re.fullmatch(r"[0-9a-f-]{36}", session_id):
        return "", ""
    return session_id, secret


class MemoryArchive:
    """Изолированное хранилище для тестов. Не пишет файлы и не смотрит чужие дела."""

    def __init__(self):
        self.cases = {}
        self.messages = []
        self.outbox = []
        self._seq = 0

    def create_guest(self):
        guest = new_guest()
        case_id = str(uuid.uuid4())
        self.cases[case_id] = {
            "id": case_id,
            "owner_kind": "guest",
            "owner_key": guest["session_id"],
            "guest_secret_hash": guest["secret_hash"],
            "status": "active",
            "created_at": _now(),
            "closed_at": None,
        }
        guest["case_id"] = case_id
        return guest

    def create_account(self, owner_key: str):
        case_id = str(uuid.uuid4())
        self.cases[case_id] = {
            "id": case_id,
            "owner_kind": "account",
            "owner_key": owner_key,
            "guest_secret_hash": None,
            "status": "active",
            "created_at": _now(),
            "closed_at": None,
        }
        return case_id

    def case_for_guest(self, session_id: str, secret: str):
        for case in self.cases.values():
            if case["owner_kind"] == "guest" and case["owner_key"] == session_id and secret_matches(secret, case["guest_secret_hash"]):
                return case
        return None

    def case_for_account(self, owner_key: str, case_id: str):
        case = self.cases.get(case_id)
        if case and case["owner_kind"] == "account" and hmac.compare_digest(case["owner_key"], owner_key):
            return case
        return None

    def add_message(self, case, client_message_id: str, role: str, body: str, live_telegram: bool):
        if role not in {"user", "operator", "system"}:
            raise ValueError("role")
        if not re.fullmatch(r"[0-9a-f-]{36}", client_message_id or ""):
            raise ValueError("client_message_id")
        body = (body or "").strip()
        if len(body) > MAX_TEXT:
            body = body[:MAX_TEXT]
        if not body:
            raise ValueError("empty")
        for message in self.messages:
            if message["case_id"] == case["id"] and message["client_message_id"] == client_message_id:
                return message, False
        self._seq += 1
        if case["status"] == "closed":
            case["status"] = "active"
            case["closed_at"] = None
        message = {
            "id": self._seq,
            "case_id": case["id"],
            "client_message_id": client_message_id,
            "role": role,
            "body": body,
            "created_at": _now(),
            "status": "accepted",
        }
        self.messages.append(message)
        self.outbox.append({"message_id": message["id"], "target": "client", "status": "queued"})
        if live_telegram and role == "user":
            self.outbox.append({"message_id": message["id"], "target": "telegram", "status": "queued"})
        return message, True

    def close(self, case):
        case["status"] = "closed"
        case["closed_at"] = _now()
        return case

    def page(self, case, cursor: int = 0, limit: int = PAGE):
        limit = max(1, min(int(limit or PAGE), 50))
        rows = [m for m in self.messages if m["case_id"] == case["id"] and m["id"] > int(cursor or 0)]
        rows.sort(key=lambda m: m["id"])
        chunk = rows[:limit]
        nxt = chunk[-1]["id"] if len(rows) > limit else None
        return chunk, nxt


def _now():
    return datetime.now(timezone.utc).isoformat()


_MEMORY = MemoryArchive()


def memory_store() -> MemoryArchive:
    return _MEMORY


def reset_memory():
    global _MEMORY
    _MEMORY = MemoryArchive()


async def pg_create_guest(con):
    guest = new_guest()
    case_id = str(uuid.uuid4())
    await con.execute(
        "INSERT INTO support_case_v2 (id, owner_kind, owner_key, guest_secret_hash) VALUES ($1::uuid, 'guest', $2, $3)",
        case_id, guest["session_id"], guest["secret_hash"],
    )
    guest["case_id"] = case_id
    return guest


async def pg_case_for_guest(con, session_id: str, secret: str):
    row = await con.fetchrow(
        "SELECT id::text AS id, status, guest_secret_hash FROM support_case_v2 WHERE owner_kind='guest' AND owner_key=$1",
        session_id,
    )
    if not row or not secret_matches(secret, row["guest_secret_hash"]):
        return None
    return row


async def pg_add_message(con, case_id: str, client_message_id: str, body: str, live_telegram: bool):
    if not re.fullmatch(r"[0-9a-f-]{36}", client_message_id or ""):
        raise ValueError("client_message_id")
    body = (body or "").strip()
    if not body:
        raise ValueError("empty")
    body = body[:MAX_TEXT]
    async with con.transaction():
        row = await con.fetchrow(
            """INSERT INTO support_case_message_v2 (case_id, client_message_id, role, body)
               VALUES ($1::uuid, $2::uuid, 'user', $3)
               ON CONFLICT (case_id, client_message_id) DO NOTHING
               RETURNING id""",
            case_id, client_message_id, body,
        )
        created = row is not None
        if row is None:
            row = await con.fetchrow(
                "SELECT id FROM support_case_message_v2 WHERE case_id=$1::uuid AND client_message_id=$2::uuid",
                case_id, client_message_id,
            )
        await con.execute(
            """INSERT INTO support_delivery_outbox_v2 (message_id, target)
               VALUES ($1, 'client') ON CONFLICT (message_id, target) DO NOTHING""",
            row["id"],
        )
        if live_telegram:
            await con.execute(
                """INSERT INTO support_delivery_outbox_v2 (message_id, target)
                   VALUES ($1, 'telegram') ON CONFLICT (message_id, target) DO NOTHING""",
                row["id"],
            )
        await con.execute(
            "UPDATE support_case_v2 SET status='active', closed_at=NULL WHERE id=$1::uuid AND status='closed'",
            case_id,
        )
    return {"id": row["id"], "client_message_id": client_message_id, "body": body, "status": "accepted"}, created


async def pg_page(con, case_id: str, cursor: int = 0, limit: int = PAGE):
    limit = max(1, min(int(limit or PAGE), 50))
    rows = await con.fetch(
        """SELECT id, client_message_id::text AS client_message_id, role, body, created_at
           FROM support_case_message_v2
           WHERE case_id=$1::uuid AND id > $2
           ORDER BY id
           LIMIT $3""",
        case_id, int(cursor or 0), limit + 1,
    )
    chunk = rows[:limit]
    nxt = chunk[-1]["id"] if len(rows) > limit else None
    return chunk, nxt


async def pg_close(con, case_id: str):
    await con.execute(
        "UPDATE support_case_v2 SET status='closed', closed_at=now() WHERE id=$1::uuid",
        case_id,
    )
