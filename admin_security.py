"""Owner-only admin sessions and operation log, isolated from public APIs."""
import asyncio
import hashlib
import json
import logging
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse
from admin_staff import SCHEMA as STAFF_SCHEMA, permitted, install_staff

log = logging.getLogger("admin_security")
TTL = 12 * 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_sessions_v1 (
    token_hash TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS admin_action_log_v1 (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    session_ref TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    http_status INTEGER NOT NULL
);
"""
PUBLIC = {"/api/admin/code", "/api/admin/login", "/api/admin/staff/login"}
# Legacy migration endpoint verifies its own TEMPLATES_KEY; preserve its established contract.
LEGACY_KEY_AUTH = {"/api/admin/import-users"}


def token_hash(token):
    if not isinstance(token, str) or len(token) != 43 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in token):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def active_session(request):
    return getattr(request.state, "admin_session", None)


def outcome(status, body):
    if status >= 400:
        return "http_error"
    try:
        obj = json.loads(body)
        if isinstance(obj, dict) and obj.get("ok") is True:
            return "ok"
        if isinstance(obj, dict) and obj.get("ok") is False:
            return "rejected"
    except (ValueError, TypeError, UnicodeDecodeError):
        pass
    return "unknown"


class AdminSecurity:
    def __init__(self, pool_getter):
        self.pool_getter = pool_getter
        self.ready_pool = None
        self.lock = asyncio.Lock()

    async def pool(self):
        pool = self.pool_getter()
        if pool is None:
            raise RuntimeError("DB unavailable")
        if self.ready_pool is not pool:
            async with self.lock:
                if self.ready_pool is not pool:
                    async with pool.acquire(timeout=3) as con:
                        await con.execute(SCHEMA + STAFF_SCHEMA, timeout=5)
                    self.ready_pool = pool
        return pool

    async def issue(self):
        token = secrets.token_urlsafe(32)
        digest = token_hash(token)
        pool = await self.pool()
        async with pool.acquire(timeout=3) as con:
            async with con.transaction():
                await con.execute("INSERT INTO admin_sessions_v1(token_hash,expires_at) VALUES($1,now()+$2*interval '1 second')", digest, TTL, timeout=3)
                await con.execute("INSERT INTO admin_action_log_v1(session_ref,action,outcome,http_status) VALUES($1,'/api/admin/login','ok',200)", digest[:16], timeout=3)
            # Retention is limited to admin metadata; no user data or business records.
            try:
                await con.execute("DELETE FROM admin_sessions_v1 WHERE expires_at < now()-interval '30 days'", timeout=3)
                await con.execute("DELETE FROM admin_action_log_v1 WHERE created_at < now()-interval '180 days'", timeout=3)
            except Exception:
                log.warning("Admin metadata cleanup deferred")
        return token

    async def authenticate(self, token):
        digest = token_hash(token)
        if not digest:
            return None
        pool = await self.pool()
        async with pool.acquire(timeout=3) as con:
            row = await con.fetchrow("""SELECT s.token_hash,s.staff_login,a.role FROM admin_sessions_v1 s
                LEFT JOIN admin_staff_v1 a ON a.login=s.staff_login
                WHERE s.token_hash=$1 AND s.revoked_at IS NULL AND s.expires_at>now()
                AND (s.staff_login IS NULL OR a.enabled)""", digest, timeout=3)
            if not row:
                return None
            return digest if row["staff_login"] is None else {"digest":digest,"role":row["role"],"actor":row["staff_login"]}

    async def record(self, digest, path, status, result):
        try:
            pool = await self.pool()
            async with pool.acquire(timeout=2) as con:
                await con.execute("INSERT INTO admin_action_log_v1(session_ref,action,outcome,http_status,actor) VALUES($1,$2,$3,$4,COALESCE((SELECT staff_login FROM admin_sessions_v1 WHERE token_hash=$5),'owner'))", digest[:16], path[:200], result, status, digest, timeout=2)
        except Exception:
            log.warning("Admin operation audit write failed")

    async def revoke(self, digest):
        pool = await self.pool()
        async with pool.acquire(timeout=3) as con:
            return await con.fetchval("UPDATE admin_sessions_v1 SET revoked_at=now() WHERE token_hash=$1 AND revoked_at IS NULL RETURNING token_hash", digest, timeout=3)


class AdminSecurityMiddleware:
    def __init__(self, app, security):
        self.app = app
        self.security = security

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        method = scope.get("method", "")
        if scope["type"] != "http" or not path.startswith("/api/admin/") or path.rstrip("/") in PUBLIC or (method == "POST" and path.rstrip("/") in LEGACY_KEY_AUTH) or method == "OPTIONS":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        token = headers.get(b"x-admin-token", b"").decode("latin1")
        try:
            digest = await self.security.authenticate(token)
        except Exception:
            return await JSONResponse({"ok": False, "error": "Не удалось проверить сессию. База временно недоступна."}, status_code=503)(scope, receive, send)
        if not digest:
            return await JSONResponse({"ok": False, "error": "Войдите в админку заново"}, status_code=401)(scope, receive, send)
        principal = digest if isinstance(digest,dict) else {"digest":digest,"role":"owner","actor":"owner"}
        if not permitted(principal["role"],method,path):
            return await JSONResponse({"ok":False,"error":"Недостаточно прав"},status_code=403)(scope,receive,send)
        digest=principal["digest"]
        scope.setdefault("state", {})["admin_session"] = digest
        scope["state"]["admin_role"]=principal["role"]
        scope["state"]["admin_actor"]=principal["actor"]
        if method not in ("POST", "PUT", "PATCH", "DELETE"):
            return await self.app(scope, receive, send)

        # Record route and outcome only. Never persist request or response bodies,
        # credentials, message texts, payment data, IP addresses or email addresses.
        status = 500
        sample = bytearray()
        overflow = False
        recorded = False

        async def record(result):
            nonlocal recorded
            if not recorded:
                recorded = True
                route = scope.get("route")
                label = getattr(route, "path", None) or "unknown_admin_route"
                try:
                    await asyncio.wait_for(self.security.record(digest, label, status, result), timeout=2.5)
                except Exception:
                    log.warning("Admin audit timeout")

        async def wrapped_send(message):
            nonlocal status, overflow
            if message["type"] == "http.response.start":
                status = message["status"]
            if message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if len(sample) + len(chunk) <= 16384 and not overflow:
                    sample.extend(chunk)
                else:
                    overflow = True
                    sample.clear()
                if not message.get("more_body", False):
                    await record("http_error" if status >= 400 else "unknown" if overflow else outcome(status, sample))
            await send(message)
        try:
            await self.app(scope, receive, wrapped_send)
        except Exception:
            await record("exception")
            raise


def install(app, pool_getter):
    security = AdminSecurity(pool_getter)
    app.add_middleware(AdminSecurityMiddleware, security=security)

    def unavailable():
        return JSONResponse({"ok": False, "error": "Административная база недоступна"}, status_code=503)

    @app.post("/api/admin/logout")
    async def logout(request: Request):
        try:
            await security.revoke(active_session(request))
            return {"ok": True}
        except Exception:
            return unavailable()

    @app.get("/api/admin/sessions")
    async def sessions(request: Request):
        try:
            pool = await security.pool()
            async with pool.acquire(timeout=3) as con:
                rows = await con.fetch("SELECT token_hash,created_at,expires_at,staff_login FROM admin_sessions_v1 WHERE revoked_at IS NULL AND expires_at>now() ORDER BY created_at DESC LIMIT 100", timeout=3)
            return {"ok": True, "items": [
                {"id": r["token_hash"], "created": r["created_at"].isoformat(),
                 "expires": r["expires_at"].isoformat(), "actor":r["staff_login"] or "owner", "current": r["token_hash"] == active_session(request)} for r in rows]}
        except Exception:
            return unavailable()

    @app.post("/api/admin/sessions/revoke")
    async def revoke(request: Request):
        try:
            data = await request.json()
            ident = data.get("id")
            if not isinstance(ident, str) or len(ident) != 64 or any(c not in "0123456789abcdef" for c in ident):
                raise ValueError()
        except (ValueError, AttributeError, TypeError):
            return JSONResponse({"ok": False, "error": "Неверная сессия"}, status_code=400)
        try:
            result = await security.revoke(ident)
            return {"ok": bool(result), "error": "" if result else "Сессия уже завершена"}
        except Exception:
            return unavailable()

    @app.get("/api/admin/audit")
    async def audit(request: Request, before: int = 0):
        try:
            pool = await security.pool()
            async with pool.acquire(timeout=3) as con:
                rows = await con.fetch("SELECT id,created_at,session_ref,action,outcome,http_status,actor FROM admin_action_log_v1 WHERE ($1::bigint<=0 OR id<$1) ORDER BY id DESC LIMIT 51", before, timeout=3)
            return {"ok": True, "more": len(rows)>50, "items": [
                {"id":r["id"],"at":r["created_at"].isoformat(),"session":r["session_ref"],"actor":r["actor"],"action":r["action"],"outcome":r["outcome"],"status":r["http_status"]} for r in rows[:50]]}
        except Exception:
            return unavailable()

    install_staff(app, security)
    return security
