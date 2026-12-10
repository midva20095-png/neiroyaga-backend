"""Архив переписки v2. Не создаёт таблицы и не включается сам.

SUPPORT_ARCHIVE_V2_ENABLED по умолчанию выключен.
Таблицы появляются только после отдельной миграции, которую этот модуль не запускает.
SUPPORT_ARCHIVE_V2_MEMORY=1 — только изолированный тест, не для Railway.
Секрет гостя в базе хранится хэшем. Старый user_xxx историю не открывает.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

MAX_TEXT = 3000
MAX_ATTACH = 6 * 1024 * 1024
PAGE = 40
ALLOWED_MIME = {
    "image/jpeg", "image/png", "image/webp", "image/gif",
    "audio/webm", "audio/ogg", "audio/mpeg", "audio/mp4",
}


def enabled() -> bool:
    return os.getenv("SUPPORT_ARCHIVE_V2_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def memory_mode() -> bool:
    return os.getenv("SUPPORT_ARCHIVE_V2_MEMORY", "").strip().lower() in {"1", "true", "yes", "on"}


telegram_sender = None
LEASE_SECONDS = 30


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

    def active_account(self, owner_key: str):
        for case in self.cases.values():
            if case["owner_kind"] == "account" and case["owner_key"] == owner_key and case["status"] == "active":
                return case
        return None

    def add_message(self, case, client_message_id: str, role: str, body: str, live_telegram: bool, attachment_key: str = None, attachment_mime: str = None):
        if role not in {"user", "operator", "system"}:
            raise ValueError("role")
        if not re.fullmatch(r"[0-9a-f-]{36}", client_message_id or ""):
            raise ValueError("client_message_id")
        body = (body or "").strip()
        if len(body) > MAX_TEXT:
            body = body[:MAX_TEXT]
        if not body and not attachment_key:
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
            "attachment_key": attachment_key,
            "attachment_mime": attachment_mime,
            "created_at": _now(),
            "status": "accepted",
        }
        self.messages.append(message)
        self._queue(message["id"], "client")
        if live_telegram and role == "user":
            self._queue(message["id"], "telegram")
        return message, True

    def _queue(self, message_id: int, target: str):
        for row in self.outbox:
            if row["message_id"] == message_id and row["target"] == target:
                return row
        row = {
            "message_id": message_id, "target": target, "status": "queued",
            "attempt_count": 0, "external_id": None, "lease_until": None,
            "next_attempt_at": _now(),
        }
        self.outbox.append(row)
        return row

    def claim_telegram(self):
        now = datetime.now(timezone.utc)
        claimed = []
        for row in self.outbox:
            if not _due(row, now):
                continue
            row["status"] = "processing"
            row["attempt_count"] += 1
            row["lease_until"] = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
            claimed.append(row)
        return claimed

    def settle(self, message_id: int, target: str, outcome: str, external_id: str = None):
        for row in self.outbox:
            if row["message_id"] == message_id and row["target"] == target:
                row["status"] = outcome
                row["lease_until"] = None
                if external_id:
                    row["external_id"] = external_id
                if outcome == "failed":
                    delay = min(3600, 2 ** int(row.get("attempt_count") or 1))
                    row["next_attempt_at"] = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                return row
        return None

    def ack_client(self, case, cursor: int):
        ids = {message["id"] for message in self.messages if message["case_id"] == case["id"] and message["id"] <= int(cursor)}
        for row in self.outbox:
            if row["target"] == "client" and row["message_id"] in ids and row["status"] == "queued":
                row["status"] = "delivered"
                row["lease_until"] = None

    def message_by_id(self, message_id: int):
        for message in self.messages:
            if message["id"] == message_id:
                return message
        return None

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


def _due(row, now):
    if row.get("target") != "telegram":
        return False
    if row.get("status") in {"delivered", "unknown"}:
        return False
    nxt = row.get("next_attempt_at")
    if nxt and datetime.fromisoformat(nxt) > now:
        return False
    lease = row.get("lease_until")
    if row.get("status") == "processing" and lease and datetime.fromisoformat(lease) > now:
        return False
    return row.get("status") in {"queued", "failed", "processing"}


_MEMORY = MemoryArchive()


def memory_store() -> MemoryArchive:
    return _MEMORY


def reset_memory():
    global _MEMORY
    _MEMORY = MemoryArchive()
    _limits.clear()


_limits = {}


def allow(key: str, limit: int = 30, window: int = 60) -> bool:
    now = time.monotonic()
    hits = [stamp for stamp in _limits.get(key, []) if now - stamp < window]
    if len(hits) >= limit:
        _limits[key] = hits
        return False
    hits.append(now)
    _limits[key] = hits
    return True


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


async def pg_add_message(con, case_id: str, client_message_id: str, body: str, live_telegram: bool, attachment_key: str = None, role: str = "user"):
    if role not in {"user", "operator", "system"}:
        raise ValueError("role")
    if not re.fullmatch(r"[0-9a-f-]{36}", client_message_id or ""):
        raise ValueError("client_message_id")
    body = (body or "").strip()
    if len(body) > MAX_TEXT:
        body = body[:MAX_TEXT]
    if not body and not attachment_key:
        raise ValueError("empty")
    stored_body = body or None
    async with con.transaction():
        row = await con.fetchrow(
            """INSERT INTO support_case_message_v2 (case_id, client_message_id, role, body, attachment_key)
               VALUES ($1::uuid, $2::uuid, $3, $4, $5)
               ON CONFLICT (case_id, client_message_id) DO NOTHING
               RETURNING id""",
            case_id, client_message_id, role, stored_body, attachment_key,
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
        if live_telegram and role == "user":
            await con.execute(
                """INSERT INTO support_delivery_outbox_v2 (message_id, target)
                   VALUES ($1, 'telegram') ON CONFLICT (message_id, target) DO NOTHING""",
                row["id"],
            )
        await con.execute(
            "UPDATE support_case_v2 SET status='active', closed_at=NULL WHERE id=$1::uuid AND status='closed'",
            case_id,
        )
    return {
        "id": row["id"], "client_message_id": client_message_id, "body": stored_body or "",
        "attachment_key": attachment_key, "status": "accepted",
    }, created


class IsolatedSqlConn:
    """Память с теми же операциями, что и PostgreSQL-функции. К рабочей базе не подключается."""

    def __init__(self):
        self.cases = []
        self.messages = []
        self.outbox = []
        self.files = {}
        self._seq = 0

    def transaction(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, sql, *args):
        await self.fetchrow(sql, *args)

    async def fetchrow(self, sql, *args):
        text = " ".join(sql.split())
        if text.startswith("INSERT INTO support_case_v2") and "'guest'" in text:
            self.cases.append({
                "id": args[0], "owner_kind": "guest", "owner_key": args[1],
                "guest_secret_hash": args[2], "status": "active", "created_at": _now(),
            })
            return None
        if text.startswith("INSERT INTO support_case_v2") and "'account'" in text:
            self.cases.append({
                "id": args[0], "owner_kind": "account", "owner_key": args[1],
                "guest_secret_hash": None, "status": "active", "created_at": _now(),
            })
            return None
        if text.startswith("SELECT id::text AS id, status, guest_secret_hash"):
            for case in self.cases:
                if case["owner_kind"] == "guest" and case["owner_key"] == args[0]:
                    return case
            return None
        if "owner_kind='account' AND owner_key=$1 AND status='active'" in text:
            found = [c for c in self.cases if c["owner_kind"] == "account" and c["owner_key"] == args[0] and c["status"] == "active"]
            return found[-1] if found else None
        if "owner_kind='account' AND id=$1::uuid" in text:
            for case in self.cases:
                if case["owner_kind"] == "account" and case["id"] == args[0]:
                    return case
            return None
        if text.startswith("INSERT INTO support_case_message_v2"):
            for message in self.messages:
                if message["case_id"] == args[0] and message["client_message_id"] == args[1]:
                    return None
            self._seq += 1
            message = {
                "id": self._seq, "case_id": args[0], "client_message_id": args[1],
                "role": args[2], "body": args[3], "attachment_key": args[4],
                "created_at": _now(), "status": "accepted",
            }
            self.messages.append(message)
            return {"id": message["id"]}
        if text.startswith("SELECT id FROM support_case_message_v2"):
            for message in self.messages:
                if message["case_id"] == args[0] and message["client_message_id"] == args[1]:
                    return {"id": message["id"]}
            return None
        if text.startswith("INSERT INTO support_delivery_outbox_v2"):
            target = "telegram" if "'telegram'" in text else "client"
            for row in self.outbox:
                if row["message_id"] == args[0] and row["target"] == target:
                    return None
            self.outbox.append({
                "message_id": args[0], "target": target, "status": "queued",
                "attempt_count": 0, "external_id": None, "lease_until": None,
                "next_attempt_at": _now(),
            })
            return None
        if text.startswith("UPDATE support_case_v2 SET status='active'"):
            for case in self.cases:
                if case["id"] == args[0] and case["status"] == "closed":
                    case["status"] = "active"
            return None
        if text.startswith("UPDATE support_case_v2 SET status='closed'"):
            for case in self.cases:
                if case["id"] == args[0]:
                    case["status"] = "closed"
            return None
        if text.startswith("UPDATE support_delivery_outbox_v2 SET status='delivered'") and "target='client'" in text:
            limit = int(args[1])
            ids = {message["id"] for message in self.messages if message["case_id"] == args[0] and message["id"] <= limit}
            for row in self.outbox:
                if row["target"] == "client" and row["message_id"] in ids and row["status"] == "queued":
                    row["status"] = "delivered"
                    row["lease_until"] = None
            return None
        if text.startswith("UPDATE support_delivery_outbox_v2 SET status='delivered'"):
            for row in self.outbox:
                if row["message_id"] == args[1] and row["target"] == "telegram":
                    row["status"] = "delivered"
                    row["external_id"] = args[0]
            return None
        if text.startswith("UPDATE support_delivery_outbox_v2 SET status='failed'"):
            for row in self.outbox:
                if row["message_id"] == args[0] and row["target"] == "telegram":
                    row["status"] = "failed"
                    row["lease_until"] = None
                    delay = min(3600, 2 ** int(row.get("attempt_count") or 1))
                    row["next_attempt_at"] = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
            return None
        if "WHERE m.attachment_key=$1" in text:
            for message in self.messages:
                if message.get("attachment_key") == args[0]:
                    for case in self.cases:
                        if case["id"] == message["case_id"]:
                            return case
            return None
        if text.startswith("UPDATE support_delivery_outbox_v2 SET status='unknown'"):
            for row in self.outbox:
                if row["message_id"] == args[0] and row["target"] == "telegram":
                    row["status"] = "unknown"
            return None
        if text.startswith("SELECT id, body, attachment_key"):
            for message in self.messages:
                if message["id"] == args[0]:
                    return message
            return None
        raise AssertionError("неизвестный SQL: " + text[:180])

    async def fetch(self, sql, *args):
        text = " ".join(sql.split())
        if text.startswith("UPDATE support_delivery_outbox_v2"):
            now = datetime.now(timezone.utc)
            claimed = []
            for row in self.outbox:
                if not _due(row, now):
                    continue
                row["status"] = "processing"
                row["attempt_count"] += 1
                row["lease_until"] = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
                claimed.append({"message_id": row["message_id"]})
            return claimed
        if "FROM support_case_message_v2" not in text:
            raise AssertionError(text[:180])
        rows = [m for m in self.messages if m["case_id"] == args[0] and m["id"] > int(args[1])]
        rows.sort(key=lambda item: item["id"])
        return rows[: int(args[2])]

    async def fetchval(self, sql, *args):
        if "support_case_v2" in sql:
            return "support_case_v2"
        return None


class IsolatedPool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        return self

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return False


async def pg_settle(con, message_id: int, outcome: str, external_id: str = None):
    if outcome == "delivered":
        await con.execute(
            "UPDATE support_delivery_outbox_v2 SET status='delivered', external_id=$1 WHERE message_id=$2 AND target='telegram'",
            external_id, message_id,
        )
    elif outcome == "failed":
        await con.execute(
            "UPDATE support_delivery_outbox_v2 SET status='failed' WHERE message_id=$1 AND target='telegram'",
            message_id,
        )
    else:
        await con.execute(
            "UPDATE support_delivery_outbox_v2 SET status='unknown' WHERE message_id=$1 AND target='telegram'",
            message_id,
        )


async def pg_deliver_telegram(con, sender):
    claimed = await con.fetch(
        """UPDATE support_delivery_outbox_v2
           SET status='processing', attempt_count = attempt_count + 1
           WHERE target='telegram' AND status IN ('queued','failed')
           RETURNING message_id""",
    )
    for row in claimed:
        message = await con.fetchrow(
            "SELECT id, body, attachment_key FROM support_case_message_v2 WHERE id=$1",
            row["message_id"],
        )
        try:
            external = sender(message)
        except Exception:
            await pg_settle(con, row["message_id"], "failed")
            continue
        if not external:
            await pg_settle(con, row["message_id"], "unknown")
        else:
            await pg_settle(con, row["message_id"], "delivered", str(external))
    return claimed


async def pg_page(con, case_id: str, cursor: int = 0, limit: int = PAGE):
    limit = max(1, min(int(limit or PAGE), 50))
    rows = await con.fetch(
        """SELECT id, client_message_id::text AS client_message_id, role, body, attachment_key, created_at
           FROM support_case_message_v2
           WHERE case_id=$1::uuid AND id > $2
           ORDER BY id
           LIMIT $3""",
        case_id, int(cursor or 0), limit + 1,
    )
    chunk = rows[:limit]
    nxt = chunk[-1]["id"] if len(rows) > limit else None
    return chunk, nxt


async def pg_ack_client(con, case_id: str, cursor: int):
    await con.execute(
        """UPDATE support_delivery_outbox_v2 SET status='delivered'
           WHERE target='client' AND status='queued' AND message_id IN
           (SELECT id FROM support_case_message_v2 WHERE case_id=$1::uuid AND id<=$2)""",
        case_id, int(cursor),
    )


async def pg_close(con, case_id: str):
    await con.execute(
        "UPDATE support_case_v2 SET status='closed', closed_at=now() WHERE id=$1::uuid",
        case_id,
    )


async def pg_open_account(con, owner_key: str):
    row = await con.fetchrow(
        """SELECT id::text AS id, status FROM support_case_v2
           WHERE owner_kind='account' AND owner_key=$1 AND status='active'
           ORDER BY created_at DESC LIMIT 1""",
        owner_key,
    )
    if row:
        return {"case_id": row["id"], "status": row["status"], "created": False}
    case_id = str(uuid.uuid4())
    await con.execute(
        "INSERT INTO support_case_v2 (id, owner_kind, owner_key, guest_secret_hash) VALUES ($1::uuid, 'account', $2, NULL)",
        case_id, owner_key,
    )
    return {"case_id": case_id, "status": "active", "created": True}


async def pg_case_for_account(con, owner_key: str, case_id: str):
    if not owner_key or not case_id:
        return None
    row = await con.fetchrow(
        """SELECT id::text AS id, status, owner_key FROM support_case_v2
           WHERE owner_kind='account' AND id=$1::uuid""",
        case_id,
    )
    if not row or not _same(row["owner_key"], owner_key):
        return None
    return row


def _same(left, right) -> bool:
    left, right = str(left or ""), str(right or "")
    if len(left) != len(right) or not left:
        return False
    return hmac.compare_digest(left, right)


async def pg_attachment_case(con, key: str):
    return await con.fetchrow(
        """SELECT c.id::text AS id, c.owner_kind, c.owner_key, c.guest_secret_hash
           FROM support_case_message_v2 m
           JOIN support_case_v2 c ON c.id=m.case_id
           WHERE m.attachment_key=$1""",
        key,
    )


def parse_data_url(value: str):
    if not isinstance(value, str) or not value.startswith("data:") or "," not in value:
        raise ValueError("mime")
    head, payload = value.split(",", 1)
    mime = head[5:].split(";")[0].strip().lower()
    if mime not in ALLOWED_MIME or ";base64" not in head.lower():
        raise ValueError("mime")
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise ValueError("mime") from exc
    if not raw or len(raw) > MAX_ATTACH:
        raise ValueError("size")
    return mime, raw


def save_attachment(directory, mime: str, raw: bytes) -> str:
    folder = os.fspath(directory)
    os.makedirs(folder, exist_ok=True)
    key = uuid.uuid4().hex
    path = os.path.join(folder, key)
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(folder):
        raise ValueError("path")
    with open(path, "wb") as handle:
        handle.write(raw)
    return key


def deliver_enabled() -> bool:
    return os.getenv("SUPPORT_ARCHIVE_V2_DELIVER", "").strip().lower() in {"1", "true", "yes", "on"}


def deliver_telegram(store: MemoryArchive, sender):
    """Отправляет только строки outbox с целью telegram. Повтор уже доставленного не шлёт."""
    sent = []
    for row in store.claim_telegram():
        message = store.message_by_id(row["message_id"])
        try:
            external = sender(message)
        except Exception:
            store.settle(row["message_id"], "telegram", "failed")
            sent.append(row)
            continue
        if not external:
            store.settle(row["message_id"], "telegram", "unknown")
        else:
            store.settle(row["message_id"], "telegram", "delivered", str(external))
        sent.append(row)
    return sent
