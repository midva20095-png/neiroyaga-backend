"""CI-only integration tests; never connect to production."""
import asyncio
import base64
import os
import unittest
from unittest.mock import AsyncMock, patch

import asyncpg
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from admin_security import AdminSecurity, AdminSecurityMiddleware, active_session, outcome, token_hash
from admin_alerts import AdminAlerts, make_identity


class MiddlewareTest(unittest.TestCase):
    def test_auth_scope_and_audit(self):
        app = FastAPI()
        security = AdminSecurity(lambda: None)
        security.authenticate = AsyncMock(side_effect=lambda token: "a" * 64 if token == "valid" else None)
        security.record = AsyncMock()
        app.add_middleware(AdminSecurityMiddleware, security=security)

        @app.get("/public")
        async def public():
            return {"ok": True}

        @app.post("/api/admin/change")
        async def change(request: Request):
            self.assertEqual(active_session(request), "a" * 64)
            return {"ok": False, "error": "declined"}

        @app.post("/api/admin/login")
        async def login():
            return {"ok": True}

        @app.post("/api/admin/import-users")
        async def import_users(request: Request):
            body = await request.json()
            return {"ok": body.get("key") == "test-legacy-key"}

        client = TestClient(app)
        self.assertTrue(client.post("/api/admin/import-users",json={"key":"test-legacy-key"}).json()["ok"])
        self.assertFalse(client.post("/api/admin/import-users",json={"key":"wrong"}).json()["ok"])
        self.assertEqual(client.get("/public").status_code, 200)
        self.assertEqual(client.post("/api/admin/login").status_code, 200)
        self.assertEqual(security.authenticate.await_count, 0)
        self.assertEqual(client.post("/api/admin/change").status_code, 401)
        self.assertEqual(client.post("/api/admin/change", headers={"x-admin-token":"valid"}).status_code, 200)
        security.record.assert_awaited_once_with("a"*64, "/api/admin/change", 200, "rejected")
        security.authenticate.side_effect = RuntimeError("db")
        self.assertEqual(client.post("/api/admin/change", headers={"x-admin-token":"valid"}).status_code, 503)

    def test_outcome_not_guessed(self):
        self.assertEqual(outcome(200, b'{"ok":true}'), "ok")
        self.assertEqual(outcome(200, b'{"ok":false}'), "rejected")
        self.assertEqual(outcome(200, b'{"password":"secret"}'), "unknown")
        self.assertEqual(outcome(500, b'{"ok":true}'), "http_error")
        self.assertIsNone(token_hash("legacy.token"))


@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES") == "1", "CI database not enabled")
class PostgresTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Hard-coded local CI database. Do not read DATABASE_URL or production settings.
        self.pool = await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci", min_size=1,max_size=3)
        self.security = AdminSecurity(lambda: self.pool)
        self.alerts = AdminAlerts(lambda: self.pool)
        await self.security.pool()
        await self.alerts.pool()
        async with self.pool.acquire() as con:
            await con.execute("TRUNCATE admin_action_log_v1,admin_sessions_v1,admin_push_outbox_v1,admin_push_devices,admin_support_alerts,admin_push_identity RESTART IDENTITY")

    async def asyncTearDown(self):
        await self.alerts.close()
        await self.pool.close()

    async def test_session_issue_restart_revoke(self):
        token = await self.security.issue()
        digest = token_hash(token)
        self.assertNotEqual(digest, token)
        after_restart = AdminSecurity(lambda: self.pool)
        self.assertEqual(await after_restart.authenticate(token), digest)
        await after_restart.revoke(digest)
        self.assertIsNone(await self.security.authenticate(token))
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM admin_action_log_v1 WHERE action='/api/admin/login'"), 1)

    async def test_alert_survives_restart_and_delivers_once(self):
        _, public = make_identity()
        secret = base64.urlsafe_b64encode(b"x"*16).decode().rstrip("=")
        async with self.pool.acquire() as con:
            await self.alerts.identity(con, create=True)
            await con.execute("INSERT INTO admin_push_devices(id,endpoint,p256dh,auth) VALUES('device','https://fcm.googleapis.com/fcm/send/test', $1,$2)",public,secret)
        # Persist event without dispatching, simulating a process exit after commit.
        with patch.object(self.alerts, "kick"):
            await self.alerts.capture("user_test", "private message that must not be stored")
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM admin_push_outbox_v1"), 1)
            row = await con.fetchrow("SELECT client_id,kind FROM admin_support_alerts")
            self.assertEqual(dict(row), {"client_id":"user_test","kind":"text"})
        self.alerts = AdminAlerts(lambda: self.pool)
        with patch("admin_alerts.send_push",return_value="sent") as push:
            await asyncio.wait_for(self.alerts.drain(),timeout=5)
            push.assert_called_once()
            await asyncio.wait_for(self.alerts.drain(),timeout=5)
            push.assert_called_once()
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM admin_push_outbox_v1"), 0)
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM admin_support_alerts"), 1)

    async def test_retry_is_persisted_per_device(self):
        _, public = make_identity()
        secret = base64.urlsafe_b64encode(b"x"*16).decode().rstrip("=")
        async with self.pool.acquire() as con:
            await self.alerts.identity(con, create=True)
            await con.execute("INSERT INTO admin_push_devices(id,endpoint,p256dh,auth) VALUES('device','https://fcm.googleapis.com/fcm/send/test',$1,$2)",public,secret)
        with patch.object(self.alerts,"kick"):
            await self.alerts.capture("user_test","hello")
        with patch("admin_alerts.send_push",return_value="failed") as push:
            self.alerts.kick()
            for _ in range(100):
                async with self.pool.acquire() as con:
                    attempts = await con.fetchval("SELECT attempts FROM admin_push_outbox_v1")
                if attempts == 1 and push.call_count:
                    break
                await asyncio.sleep(.02)
            await self.alerts.close()
            self.assertEqual(attempts,1)
            self.assertEqual(push.call_count,1)
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM admin_push_outbox_v1 WHERE due_at>now()"),1)
            await con.execute("UPDATE admin_push_outbox_v1 SET due_at=now()")
        self.alerts = AdminAlerts(lambda: self.pool)
        with patch("admin_alerts.send_push",return_value="sent"):
            await asyncio.wait_for(self.alerts.drain(),timeout=5)
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM admin_push_outbox_v1"),0)
