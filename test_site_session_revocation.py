import unittest
from contextlib import asynccontextmanager

import site_session
from site_socket_guard import close_connections
from site_session_revocation import RevocationRegistry, SCHEMA, UPSERT, LOAD, CLEAN, LOOKUP


class FakePool:
    def __init__(self):
        self.rows = {}
        self.fail = False
        self.calls = []

    @asynccontextmanager
    async def acquire(self):
        if self.fail:
            raise ConnectionError("fixture unavailable")
        yield self

    async def execute(self, sql, *args):
        self.calls.append(sql)
        if sql == UPSERT:
            key, exp = args
            self.rows[key] = max(exp, self.rows.get(key, 0))
        elif sql == CLEAN:
            self.rows = {k: v for k, v in self.rows.items() if v > args[0]}
        elif sql != SCHEMA:
            raise AssertionError("Unexpected SQL")

    async def fetchval(self, sql, key, now):
        self.calls.append(sql)
        assert sql == LOOKUP
        exp = self.rows.get(key)
        return exp if exp is not None and exp > now else None

    async def fetch(self, sql, *args):
        self.calls.append(sql)
        if sql == LOAD:
            now, = args
            keys = self.rows
        else:
            assert "fingerprint = ANY" in sql
            keys, now = args
        return [{"fingerprint": k, "expires_at": v}
                for k, v in self.rows.items() if v > now and k in keys]


class RevocationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 100
        self.pool = FakePool()
        self.registry = RevocationRegistry(self.pool, lambda: self.now)
        self.a = site_session.claims(
            site_session.issue("fixture@example.invalid", "fixture", 60, now=100),
            "fixture", now=101)
        self.b = site_session.claims(
            site_session.issue("fixture@example.invalid", "fixture", 60, now=100),
            "fixture", now=101)

    async def test_initial_load_required_and_no_queries_on_lookup(self):
        self.assertTrue(self.registry.is_revoked(self.a))
        await self.registry.initialize()
        before = len(self.pool.calls)
        self.assertFalse(self.registry.is_revoked(self.a))
        self.assertFalse(self.registry.is_revoked(self.b))
        self.assertEqual(len(self.pool.calls), before)

    async def test_revoke_one_device_and_reload_after_restart(self):
        await self.registry.initialize()
        await self.registry.revoke(self.a)
        await self.registry.revoke(self.a)
        self.assertTrue(self.registry.is_revoked(self.a))
        self.assertFalse(self.registry.is_revoked(self.b))
        self.assertEqual(self.pool.rows, {self.a.fingerprint: self.a.expires})
        restarted = RevocationRegistry(self.pool, lambda: self.now)
        await restarted.initialize()
        self.assertTrue(restarted.is_revoked(self.a))
        self.assertFalse(restarted.is_revoked(self.b))

    async def test_storage_failure_is_not_success(self):
        self.pool.fail = True
        with self.assertRaises(ConnectionError):
            await self.registry.initialize()
        self.assertFalse(self.registry.ready)
        self.assertTrue(self.registry.is_revoked(self.a))
        self.pool.fail = False
        await self.registry.initialize()
        self.pool.fail = True
        with self.assertRaises(ConnectionError):
            await self.registry.revoke(self.a)
        self.assertFalse(self.registry.is_revoked(self.a))

    async def test_refresh_and_expired_cleanup(self):
        await self.registry.initialize()
        other = RevocationRegistry(self.pool, lambda: self.now)
        await other.initialize()
        await other.revoke(self.a)
        await self.registry.refresh()
        self.assertTrue(self.registry.is_revoked(self.a))
        self.now = 160
        await self.registry.refresh()
        self.assertEqual(self.pool.rows, {})
        self.assertEqual(self.registry._revoked, {})

    async def test_authoritative_lookup_does_not_accept_stale_negative(self):
        await self.registry.initialize()
        other = RevocationRegistry(self.pool, lambda: self.now)
        await other.initialize()
        self.assertFalse(await self.registry.is_revoked_authoritative(self.a))
        await other.revoke(self.a)
        self.assertFalse(self.registry.is_revoked(self.a))
        self.assertTrue(await self.registry.is_revoked_authoritative(self.a))
        self.assertFalse(await self.registry.is_revoked_authoritative(self.b))
        before = len(self.pool.calls)
        self.assertTrue(await self.registry.is_revoked_authoritative(self.a))
        self.assertEqual(len(self.pool.calls), before)

    async def test_authoritative_lookup_fails_closed_before_ready_or_after_expiry(self):
        self.assertTrue(await self.registry.is_revoked_authoritative(self.a))
        await self.registry.initialize()
        self.pool.fail = True
        with self.assertRaises(ConnectionError):
            await self.registry.is_revoked_authoritative(self.a)
        self.now = 160
        self.assertTrue(await self.registry.is_revoked_authoritative(self.a))

    async def test_idle_batch_checks_only_revoked_and_expired_sessions(self):
        await self.registry.initialize()
        other = RevocationRegistry(self.pool, lambda: self.now)
        await other.initialize()
        await other.revoke(self.a)
        before = len(self.pool.calls)
        self.assertEqual(await self.registry.revoked_active([]), set())
        self.assertEqual(len(self.pool.calls), before)
        self.assertEqual(await self.registry.revoked_active([self.a, self.b]), {self.a.fingerprint})
        self.now = 160
        self.assertEqual(await self.registry.revoked_active([self.a, self.b]), {self.a.fingerprint, self.b.fingerprint})


class MainSessionIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import ast
        from pathlib import Path
        self.pool = FakePool()
        self.registry = RevocationRegistry(self.pool)
        await self.registry.initialize()
        self.secret = "fixture-secret"
        self.email = "fixture@example.invalid"
        self.token = site_session.issue(self.email, self.secret, 3600)
        self.other = site_session.issue(self.email, self.secret, 3600)
        class HTTPError(Exception):
            def __init__(self, status_code, detail):
                self.status_code = status_code
        class Result:
            def __init__(self, content, status_code=200, headers=None):
                self.content = content
                self.status_code = status_code
                self.headers = headers
        self.HTTPError = HTTPError
        self.env = {
            "site_session": site_session, "APP_SECRET": self.secret,
            "SESSION_REVOCATION_ENABLED": True, "REQUIRE_TOKEN": True,
            "_session_registry": self.registry, "HTTPException": HTTPError,
            "JSONResponse": Result, "Request": object,
            "close_connections": close_connections, "_active_session_sockets": set(),
            "_account_generation": self._generation,
        }
        tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
        names = {"check_token", "is_authorized", "token_subject", "revoke_site_session"}
        selected = []
        for fn in tree.body:
            if isinstance(fn, ast.AsyncFunctionDef) and fn.name in names:
                fn.decorator_list = []
                selected.append(fn)
        self.assertEqual({fn.name for fn in selected}, names)
        exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])),
                     "actual_session_integration", "exec"), self.env)

    def request(self, token, query=None):
        from types import SimpleNamespace
        return SimpleNamespace(headers={"authorization": "Bearer " + token},
                               query_params=query or {})

    async def test_logout_invalidates_only_requested_session_and_is_idempotent(self):
        authorize = self.env["is_authorized"]
        logout = self.env["revoke_site_session"]
        self.assertTrue(await authorize(self.email, self.token))
        response = await logout(self.request(self.token))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertFalse(await authorize(self.email, self.token))
        self.assertTrue(await authorize(self.email, self.other))
        self.assertEqual((await logout(self.request(self.token))).status_code, 200)
        self.assertFalse(await authorize("other@example.invalid", self.other))

    async def test_reject_query_credentials_and_fail_closed_on_storage_error(self):
        logout = self.env["revoke_site_session"]
        self.assertEqual((await logout(self.request(self.token, {"token": self.token}))).status_code, 401)
        self.assertEqual((await logout(self.request("invalid"))).status_code, 401)
        self.pool.fail = True
        self.assertEqual((await logout(self.request(self.token))).status_code, 503)
        with self.assertRaises(self.HTTPError) as error:
            await self.env["is_authorized"](self.email, self.token)
        self.assertEqual(error.exception.status_code, 503)
        self.assertFalse(await self.env["is_authorized"](self.email, self.token, socket=True))

    async def _generation(self, email):
        return 0

    async def test_password_generation_is_checked_only_while_revocation_is_on(self):
        self.env["SESSION_REVOCATION_ENABLED"] = False
        async def generation(email):
            return 1
        self.env["_account_generation"] = generation
        self.assertTrue(await self.env["is_authorized"](self.email, self.token))
        self.env["SESSION_REVOCATION_ENABLED"] = True
        self.assertFalse(await self.env["is_authorized"](self.email, self.token))

    async def test_missing_generation_fails_closed_instead_of_restoring_zero(self):
        async def generation(email):
            raise RuntimeError("column missing")
        self.env["_account_generation"] = generation
        with self.assertRaises(self.HTTPError) as error:
            await self.env["is_authorized"](self.email, self.token)
        self.assertEqual(error.exception.status_code, 503)

    async def test_disabled_flag_does_not_require_the_registry(self):
        self.env["SESSION_REVOCATION_ENABLED"] = False
        self.pool.fail = True
        self.assertTrue(await self.env["is_authorized"](self.email, self.token))
        self.env["SESSION_REVOCATION_ENABLED"] = True
        with self.assertRaises(self.HTTPError) as error:
            await self.env["is_authorized"](self.email, self.token)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual((await self.env["revoke_site_session"](self.request(self.token))).status_code, 503)


class ArchiveSessionAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_account_archive_uses_central_revocation_and_guest_stays_separate(self):
        import ast
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        calls = []
        async def subject(token, *, socket=False):
            calls.append((token, socket))
            return "fixture@example.invalid" if token == "live" else ""
        main = SimpleNamespace(token_subject=subject, support_acc_id=lambda email: "account-owner")
        archive = SimpleNamespace(
            parse_guest_header=lambda auth: ("guest-id", "guest-secret") if auth == "Guest fixture" else ("", ""),
            secret_matches=lambda secret, digest: secret == "guest-secret" and digest == "fixture-hash",
            _same=lambda a,b: a == b)
        tree = ast.parse(Path(__file__).with_name("support_http.py").read_text(encoding="utf-8"))
        fns = [fn for fn in tree.body if isinstance(fn, ast.AsyncFunctionDef) and fn.name in {"_account_owner", "_owns"}]
        self.assertEqual(len(fns), 2)
        env = {"support_archive": archive}
        exec(compile(ast.fix_missing_locations(ast.Module(body=fns,type_ignores=[])), "archive_session", "exec"),env)
        account = {"owner_kind":"account","owner_key":"account-owner"}
        guest = {"owner_kind":"guest","owner_key":"guest-id","guest_secret_hash":"fixture-hash"}
        with patch.dict(sys.modules, {"main":main}):
            self.assertTrue(await env["_owns"](account,"Bearer live"))
            self.assertFalse(await env["_owns"](account,"Bearer revoked"))
            self.assertTrue(await env["_owns"](guest,"Guest fixture"))
            self.assertFalse(await env["_owns"](account,"Guest fixture"))
            self.assertEqual(await env["_account_owner"]("Bearer revoked",socket=True),"")
        self.assertEqual(calls,[("live",False),("revoked",False),("revoked",True)])
