"""Corrections from the 16 December 2026 audit. Synthetic rows only."""
import asyncio
import inspect
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import site_payments


class AgreedCreditTests(unittest.TestCase):
    def test_purchase_terms_beat_a_tariff_changed_before_capture(self):
        decision = site_payments.resolve_captured_payment(500, {500.0: 400}, {"credits": 525})
        self.assertEqual((decision.action, decision.credits), ("credit", 525))
        same = site_payments.resolve_captured_payment(500, {500.0: 525}, {"credits": 525})
        self.assertEqual(same.action, "credit")
        missing = site_payments.resolve_captured_payment(500, {500.0: 525}, {})
        self.assertEqual(missing.credits, 525)

    def test_known_price_is_credited_when_metadata_is_forged(self):
        forged = site_payments.resolve_captured_payment(500, {500.0: 525}, {"credits": 999999})
        self.assertEqual((forged.action, forged.credits), ("credit", 525))
        unknown = site_payments.resolve_captured_payment(777, {}, {"credits": 10})
        self.assertEqual(unknown.action, "dispute")
        self.assertEqual(unknown.credits, 10)


class AuditCorrectionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "ci-placeholder",
            "APP_SECRET": "ci-placeholder",
            "SUPPORT_KB_ENABLED": "0",
            "SUPPORT_ARCHIVE_V2_ENABLED": "0",
        }, clear=True):
            with patch("dotenv.load_dotenv", return_value=False):
                import main
        cls.main = main

    def setUp(self):
        self.main.processed_payments.clear()
        self._saved = (
            self.main.db_pool, self.main.DB_MIGRATED, self.main._session_registry,
            self.main.APP_SECRET, self.main.PAYMENT_PACKAGES,
            self.main.YOOKASSA_SHOP_ID, self.main.YOOKASSA_SECRET_KEY,
        )

    def tearDown(self):
        (self.main.db_pool, self.main.DB_MIGRATED, self.main._session_registry,
         self.main.APP_SECRET, self.main.PAYMENT_PACKAGES,
         self.main.YOOKASSA_SHOP_ID, self.main.YOOKASSA_SECRET_KEY) = self._saved

    async def test_five_logins_use_the_existing_pool_without_nesting(self):
        password = "correct-horse"
        stored = self.main.hash_password(password)
        pool = _Pool(max_size=5)
        pool.row = {"password_hash": stored, "credits": 3, "session_generation": 2}
        self._ready(pool)
        requests = [_Login(f"user{i}@example.invalid", password) for i in range(6)]
        results = await asyncio.wait_for(asyncio.gather(
            *(self.main.authenticate_user(item) for item in requests)), timeout=8)
        self.assertTrue(all(item.get("success") for item in results))
        self.assertEqual(pool.held, 0)
        self.assertLessEqual(pool.peak, 5)
        self.assertFalse(pool.nested)
        for item in results:
            claims = __import__("site_session").claims(item["token"], self.main.APP_SECRET)
            self.assertEqual(claims.generation, 2)

    async def test_password_change_during_login_does_not_issue_the_new_generation(self):
        old = self.main.hash_password("old-password")
        new = self.main.hash_password("new-password")
        con = _RaceConnection(old, new)
        result = await self.main._db_auth_on(con, "race@example.invalid", "old-password")
        self.assertFalse(result.get("success"))
        self.assertEqual(con.updates, 0)
        self.assertGreaterEqual(con.reads, 2)

    async def test_locked_generation_is_the_one_issued_when_the_password_is_unchanged(self):
        stored = self.main.hash_password("same-password")
        con = _GenerationConnection(stored)
        result = await self.main._db_auth_on(con, "gen@example.invalid", "same-password")
        self.assertTrue(result["success"])
        self.assertEqual(result["generation"], 9)
        self.assertEqual(con.updates, 1)

    async def test_health_hides_neither_a_down_database_nor_a_down_session_registry(self):
        self.main.db_pool = None
        self.main.DB_MIGRATED = False
        self.main._session_registry = SimpleNamespace(ready=True)
        down = await self.main.health()
        self.assertEqual(down.status_code, 503)
        self.assertFalse(__import__("json").loads(down.body)["database"])
        self.main.DB_MIGRATED = True
        self.main.db_pool = _SelectPool(fail=False)
        self.main._session_registry = SimpleNamespace(ready=True)
        self.assertEqual(await self.main.health(), {"ok": True})
        self.main.db_pool = _SelectPool(fail=True)
        query = await self.main.health()
        self.assertEqual(query.status_code, 503)
        self.main.db_pool = _SelectPool(fail=False)
        self.main._session_registry = None
        self.main.SESSION_REVOCATION_ENABLED = False
        self.assertEqual(await self.main.health(), {"ok": True})
        self.main.SESSION_REVOCATION_ENABLED = True
        registry = await self.main.health()
        self.assertEqual(registry.status_code, 503)
        self.main.SESSION_REVOCATION_ENABLED = False

    async def test_refund_obligation_is_stored_only_when_the_insert_succeeds(self):
        source = inspect.getsource(self.main.refund_credits)
        self.assertNotIn("обязательство сохранено", source)
        store = _RefundStore()
        self.main.db_pool = store.pool()
        self.main.DB_MIGRATED = True

        async def fail_add(*_args, **_kwargs):
            raise RuntimeError("credit update failed")

        with patch.object(self.main, "db_add", fail_add):
            balance = await self.main.refund_credits("buyer@example.invalid", 4, 10, "chat")
        self.assertEqual(balance, 10)
        self.assertEqual(len(store.due), 1)
        self.assertEqual(await self.main.replay_due_refunds(), 1)
        self.assertEqual(store.balances["buyer@example.invalid"], 4)
        self.assertEqual(await self.main.replay_due_refunds(), 0)
        self.assertEqual(store.balances["buyer@example.invalid"], 4)
        self.assertEqual(store.due, [])

        store.fail_insert = True
        with patch.object(self.main, "db_add", fail_add):
            again = await self.main.refund_credits("buyer@example.invalid", 4, 14, "chat")
        self.assertEqual(again, 14)
        self.assertEqual(store.due, [])

        self.main.db_pool = None
        self.main.DB_MIGRATED = False
        unavailable = await self.main.refund_credits("buyer@example.invalid", 4, 14, "chat")
        self.assertEqual(unavailable, 14)

    async def test_disputed_capture_is_stored_once_and_a_repeat_does_not_credit(self):
        store = _PaymentStore()
        self._payment_ready(store, {500.0: 525})
        payment = _payment(credits=10, amount="777.00")
        with patch.object(self.main, "_yookassa_request", return_value=payment):
            first = await self.main.yookassa_webhook(_Event("pay-dispute"))
            self.main.processed_payments.clear()
            second = await self.main.yookassa_webhook(_Event("pay-dispute"))
        self.assertEqual(first, {"status": "ok"})
        self.assertEqual(second, {"status": "ok"})
        self.assertEqual(len(store.disputes), 1)
        self.assertEqual(store.disputes[0][4], "tariff-mismatch")
        self.assertEqual(store.balances, {})
        self.assertEqual(store.payments, set())

    async def test_agreed_capture_credits_once_across_a_repeated_notification(self):
        store = _PaymentStore()
        self._payment_ready(store, {500.0: 400})
        payment = _payment(credits=525)
        with patch.object(self.main, "_yookassa_request", return_value=payment):
            await self.main.yookassa_webhook(_Event("pay-agreed"))
            self.main.processed_payments.clear()
            await self.main.yookassa_webhook(_Event("pay-agreed"))
        self.assertEqual(store.balances, {"buyer@example.invalid": 525})
        self.assertEqual(store.payments, {"pay-agreed"})
        self.assertEqual(store.disputes, [])

    async def test_dispute_without_a_database_asks_yookassa_to_retry(self):
        self.main.PAYMENT_PACKAGES = {500.0: 525}
        self.main.YOOKASSA_SHOP_ID = "shop"
        self.main.YOOKASSA_SECRET_KEY = "secret"
        self.main.db_pool = None
        self.main.DB_MIGRATED = False
        payment = _payment(credits=999999)
        with patch.object(self.main, "_yookassa_request", return_value=payment):
            response = await self.main.yookassa_webhook(_Event("pay-retry"))
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("pay-retry", self.main.processed_payments)

    def _ready(self, pool):
        self.main.db_pool = pool
        self.main.DB_MIGRATED = True
        self.main.APP_SECRET = "fixture-secret"
        self.main._session_registry = SimpleNamespace(ready=True)

    def _payment_ready(self, store, packages):
        self.main.db_pool = store.pool()
        self.main.DB_MIGRATED = True
        self.main.PAYMENT_PACKAGES = packages
        self.main.YOOKASSA_SHOP_ID = "shop"
        self.main.YOOKASSA_SECRET_KEY = "secret"


class _Login:
    def __init__(self, email, password):
        self.headers = {"x-real-ip": "203.0.113.10"}
        self._body = {"email": email, "password": password}

    async def json(self):
        return self._body


class _Event:
    def __init__(self, payment_id):
        self.payment_id = payment_id

    async def json(self):
        return {"event": "payment.succeeded", "object": {"id": self.payment_id}}


def _payment(credits, amount="500.00"):
    body = {
        "status": "succeeded",
        "paid": True,
        "id": "checked",
        "amount": {"value": amount, "currency": "RUB"},
        "metadata": {"email": "buyer@example.invalid", "credits": credits, "gift": "0", "vip": "0"},
    }

    class Response:
        def json(self):
            return body

    return Response()


class _NullTx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _Pool:
    def __init__(self, max_size):
        self.max_size = max_size
        self.held = 0
        self.peak = 0
        self.nested = False
        self.row = None
        self.owners = {}
        self._cond = asyncio.Condition()

    def acquire(self):
        pool = self

        class _Hold:
            async def __aenter__(self):
                task = asyncio.current_task()
                async with pool._cond:
                    if pool.owners.get(task, 0):
                        pool.nested = True
                    while pool.held >= pool.max_size:
                        await asyncio.wait_for(pool._cond.wait(), timeout=3)
                    pool.held += 1
                    pool.owners[task] = pool.owners.get(task, 0) + 1
                    pool.peak = max(pool.peak, pool.held)
                return _AuthConn(pool)

            async def __aexit__(self, *_args):
                task = asyncio.current_task()
                async with pool._cond:
                    pool.held -= 1
                    pool.owners[task] = pool.owners.get(task, 0) - 1
                    pool._cond.notify()
                return False

        return _Hold()


class _AuthConn:
    def __init__(self, pool):
        self.pool = pool

    def transaction(self):
        return _NullTx()

    async def fetchval(self, *_args):
        return 0

    async def fetchrow(self, *_args):
        return dict(self.pool.row)

    async def execute(self, *_args):
        return "OK"


class _RaceConnection:
    def __init__(self, old_hash, new_hash):
        self.old_hash = old_hash
        self.new_hash = new_hash
        self.reads = 0
        self.updates = 0

    def transaction(self):
        return _NullTx()

    async def fetchrow(self, *_args):
        self.reads += 1
        if self.reads == 1:
            return {"password_hash": self.old_hash, "credits": 1, "session_generation": 4}
        return {"password_hash": self.new_hash, "credits": 1, "session_generation": 5}

    async def execute(self, *_args):
        self.updates += 1


class _GenerationConnection:
    def __init__(self, stored):
        self.stored = stored
        self.reads = 0
        self.updates = 0

    def transaction(self):
        return _NullTx()

    async def fetchrow(self, *_args):
        self.reads += 1
        generation = 4 if self.reads == 1 else 9
        return {"password_hash": self.stored, "credits": 1, "session_generation": generation}

    async def execute(self, *_args):
        self.updates += 1


class _SelectPool:
    def __init__(self, fail):
        self.fail = fail

    def acquire(self):
        pool = self

        class _Hold:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def fetchval(self, *_args):
                if pool.fail:
                    raise OSError("database unavailable")
                return 1

        return _Hold()


class _RefundStore:
    def __init__(self):
        self.due = []
        self.balances = {}
        self.next_id = 1
        self.fail_insert = False

    def pool(self):
        store = self

        class _Pool:
            def acquire(self):
                class _Hold:
                    async def __aenter__(self):
                        return _RefundConn(store)

                    async def __aexit__(self, *_args):
                        return False

                return _Hold()

        return _Pool()


class _RefundConn:
    def __init__(self, store):
        self.store = store

    def transaction(self):
        return _NullTx()

    async def execute(self, sql, *args):
        if "INSERT INTO credit_refunds_due" in sql:
            if self.store.fail_insert:
                raise OSError("insert failed")
            self.store.due.append({
                "id": self.store.next_id, "email": args[0], "amount": args[1], "category": args[2]})
            self.store.next_id += 1
        elif "DELETE FROM credit_refunds_due" in sql:
            self.store.due = [row for row in self.store.due if row["id"] != args[0]]

    async def fetch(self, sql, *_args):
        if "credit_refunds_due" in sql:
            return [dict(row) for row in self.store.due]
        return []

    async def fetchrow(self, sql, *args):
        if "credit_refunds_due" in sql:
            for row in self.store.due:
                if row["id"] == args[0]:
                    return dict(row)
        return None

    async def fetchval(self, sql, *args):
        if "UPDATE users" in sql:
            email, amount = args
            self.store.balances[email] = self.store.balances.get(email, 0) + int(amount)
            return self.store.balances[email]
        return None


class _PaymentStore:
    def __init__(self):
        self.payments = set()
        self.disputes = []
        self.balances = {}

    def pool(self):
        store = self

        class _Pool:
            def acquire(self):
                class _Hold:
                    async def __aenter__(self):
                        return _PayConn(store)

                    async def __aexit__(self, *_args):
                        return False

                return _Hold()

        return _Pool()


class _PayConn:
    def __init__(self, store):
        self.store = store

    def transaction(self):
        return _NullTx()

    async def fetchval(self, sql, *args):
        if "FROM payments WHERE" in sql:
            return args[0] if args[0] in self.store.payments else None
        if "INSERT INTO payments" in sql:
            if args[0] in self.store.payments:
                return None
            self.store.payments.add(args[0])
            return args[0]
        if "UPDATE users SET credits" in sql:
            email, amount = args
            self.store.balances[email] = self.store.balances.get(email, 0) + int(amount)
            return self.store.balances[email]
        return None

    async def fetchrow(self, *_args):
        return None

    async def execute(self, sql, *args):
        if "payment_disputes" in sql and args[0] not in {row[0] for row in self.store.disputes}:
            self.store.disputes.append(args)


if __name__ == "__main__":
    unittest.main()
