"""Opt-in, read-only minimal account backup. Never return plaintext over HTTP."""
import asyncio
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Request
from fastapi.responses import Response, JSONResponse

MAGIC = b"NYAB1"
MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 100000
QUERY = "SELECT email, credits, password_hash FROM users ORDER BY email LIMIT 100001"


def restore_sql(table="users"):
    """Restore the three archived fields and retire every previously issued session.

    A new row starts at generation 1, so a generation-0 token cannot come back.
    An existing row moves one generation forward and does not return to an older one.
    """
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
        raise ValueError("table")
    return (
        f"INSERT INTO {table} (email, credits, password_hash, session_generation) "
        "VALUES ($1, $2, $3, 1) ON CONFLICT (email) DO UPDATE SET "
        "credits = EXCLUDED.credits, password_hash = EXCLUDED.password_hash, "
        f"session_generation = {table}.session_generation + 1"
    )


def configuration():
    if os.getenv("SITE_ACCOUNT_BACKUP_ENABLED") != "1":
        return None
    token = os.getenv("SITE_ACCOUNT_BACKUP_TOKEN", "")
    key = os.getenv("SITE_ACCOUNT_BACKUP_KEY", "")
    if not all(re.fullmatch(r"[0-9a-f]{64}", x) for x in (token, key)) or token == key:
        return None
    return token, bytes.fromhex(key)


def encode_row(row):
    email, credits, password_hash = row["email"], row["credits"], row["password_hash"]
    if (not isinstance(email, str) or not 1 <= len(email) <= 254
            or type(credits) is not int or credits < 0
            or not isinstance(password_hash, str)
            or not re.fullmatch(r"pbkdf2\$[1-9][0-9]{0,7}\$[0-9a-f]{32}\$[0-9a-f]{64}", password_hash)):
        raise ValueError("invalid account record")
    return json.dumps({"email": email, "credits": credits, "password_hash": password_hash},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")


async def snapshot(pool):
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    data = bytearray(b'{"format":"neiroyaga-accounts-v1","created_at":' + json.dumps(stamp).encode() + b',"users":[')
    count = 0
    async with pool.acquire(timeout=3) as con:
        async with con.transaction(isolation="repeatable_read", readonly=True):
            async for row in con.cursor(QUERY, prefetch=100, timeout=15):
                item = encode_row(row)
                count += 1
                if count > MAX_ROWS or len(data) + len(item) + 3 > MAX_BYTES:
                    raise ValueError("backup limit")
                if count > 1:
                    data.extend(b",")
                data.extend(item)
    data.extend(b"]}")
    return bytes(data), count


def encrypt(data, key):
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, MAGIC)


def decrypt(data, key):
    if not data.startswith(MAGIC) or not 33 <= len(data) <= MAX_BYTES + 33:
        raise ValueError("invalid archive")
    return AESGCM(key).decrypt(data[5:17], data[17:], MAGIC)


def install(app, pool_getter):
    lock = asyncio.Lock()
    last = None

    def fail(status):
        return JSONResponse({"ok": False}, status_code=status, headers={"Cache-Control": "no-store"})

    @app.post("/api/backup/accounts", include_in_schema=False)
    async def export_accounts(request: Request):
        nonlocal last
        config = configuration()
        if config is None:
            return fail(404)
        token, key = config
        auth = request.headers.get("authorization", "")
        if not re.fullmatch(r"Bearer [0-9a-f]{64}", auth) or not hmac.compare_digest(auth[7:], token):
            return fail(401)
        if (request.url.query or request.headers.get("origin") or request.headers.get("sec-fetch-site")
                or request.headers.get("transfer-encoding") or request.headers.get("content-length", "0") != "0"):
            return fail(400)
        if lock.locked():
            return fail(409)
        async with lock:
            if last is not None and time.monotonic() - last < 60:
                return fail(429)
            last = time.monotonic()
            try:
                pool = pool_getter()
                if pool is None:
                    return fail(503)
                data, count = await asyncio.wait_for(snapshot(pool), timeout=25)
                encrypted = await asyncio.to_thread(encrypt, data, key)
                return Response(encrypted, media_type="application/octet-stream", headers={
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": 'attachment; filename="neiroyaga-accounts.nybackup"',
                    "X-Backup-SHA256": hashlib.sha256(encrypted).hexdigest(), "X-Backup-Count": str(count),
                })
            except Exception:
                return fail(503)
