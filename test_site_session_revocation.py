import unittest
from contextlib import asynccontextmanager

import site_session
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

    async def fetch(self, sql, now):
        self.calls.append(sql)
        assert sql == LOAD
        return [{"fingerprint": k, "expires_at": v}
                for k, v in self.rows.items() if v > now]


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
