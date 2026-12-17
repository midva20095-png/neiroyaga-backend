"""Резерв искры для новых текстовых моделей. Рабочая база не используется."""
import os
import unittest
import uuid

import asyncpg

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("TG_ADMIN_CHAT", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)

import main
import neon_text
import spark_ledger


DSN = os.environ.get("GENERATION_TEST_DSN") or "postgresql:///genrefund?host=/var/run/postgresql&user=ubuntu"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

FX = {"day": "2026-12-15", "asOf": "2026-12-15", "rate": "83.4818"}


class SparkLedgerPostgres(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.con = await asyncpg.connect(DSN, timeout=10, command_timeout=10)
        await self.con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        await self.con.execute(main.SCHEMA_SQL)

        class Pool:
            def __init__(self, con):
                self.con = con

            def acquire(self):
                return self

            async def __aenter__(self):
                return self.con

            async def __aexit__(self, exc_type, exc, tb):
                return False

        self.pool = Pool(self.con)
        await self.con.execute(
            "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,$3)",
            "spark@example.invalid", "isolated", 10)

    async def asyncTearDown(self):
        await self.con.close()

    async def balance(self):
        row = await self.con.fetchrow("SELECT credits, sparks FROM users WHERE email=$1", "spark@example.invalid")
        return neon_text.credit_view(row["credits"], row["sparks"])

    async def test_reserve_settles_the_used_sparks_and_keeps_the_rest(self):
        charge = uuid.uuid4().hex
        plan = await spark_ledger.reserve(
            self.pool, "spark@example.invalid", charge, "gemini-4-hydrogen", "Сколько будет 2+2?", [], FX, None)
        self.assertLessEqual(plan["hold"], 500)
        self.assertEqual(await self.balance(), neon_text.from_kopecks(1000 - plan["hold"]))
        self.assertGreaterEqual(plan["hold"], 90)
        paid = await spark_ledger.settle(self.pool, charge, {"amount": 90, "facts": {"model": "gemini-4-hydrogen"}, "note": "Gemini 4 Hydrogen"})
        self.assertEqual(paid["balance"], 9.1)
        self.assertEqual(paid["cost"], 0.9)
        self.assertEqual(await self.balance(), 9.1)
        row = await self.con.fetchrow(
            "SELECT delta, delta_sparks, balance_after, balance_sparks, note FROM transactions WHERE email=$1 AND kind='spend'",
            "spark@example.invalid")
        self.assertEqual((row["delta"], row["delta_sparks"], row["balance_after"], row["balance_sparks"]), (0, -90, 9, 10))
        self.assertEqual(row["note"], "Gemini 4 Hydrogen")

    async def test_failed_answer_returns_the_reserve_without_a_spend_row(self):
        charge = uuid.uuid4().hex
        await spark_ledger.reserve(
            self.pool, "spark@example.invalid", charge, "gemini-4-neon", "Вопрос", [], FX, None)
        paid = await spark_ledger.settle(self.pool, charge, None)
        self.assertEqual(paid["balance"], 10)
        self.assertEqual(paid["cost"], 0)
        count = await self.con.fetchval("SELECT COUNT(*) FROM transactions WHERE email=$1 AND kind='spend'", "spark@example.invalid")
        self.assertEqual(count, 0)

    async def test_second_request_does_not_open_another_reserve(self):
        first = uuid.uuid4().hex
        await spark_ledger.reserve(
            self.pool, "spark@example.invalid", first, "gemini-4-neon", "Вопрос", [], FX, None)
        with self.assertRaises(neon_text.NeonError):
            await spark_ledger.reserve(
                self.pool, "spark@example.invalid", uuid.uuid4().hex, "gemini-4-hydrogen", "Ещё", [], FX, None)
        self.assertEqual(await self.con.fetchval("SELECT COUNT(*) FROM neon_charge WHERE paid IS NULL"), 1)

    async def test_expensive_model_reserves_more_than_five_credits(self):
        await self.con.execute("UPDATE users SET credits=40 WHERE email=$1", "spark@example.invalid")
        charge = uuid.uuid4().hex
        plan = await spark_ledger.reserve(
            self.pool, "spark@example.invalid", charge, "claude-fable-5", "а" * 4000, [], FX, None)
        self.assertGreater(plan["hold"], 500)
        self.assertEqual(await self.balance(), neon_text.from_kopecks(4000 - plan["hold"]))

    async def test_stale_reserve_is_returned(self):
        charge = uuid.uuid4().hex
        await spark_ledger.reserve(
            self.pool, "spark@example.invalid", charge, "gemini-4-neon", "Вопрос", [], FX, None)
        await self.con.execute("UPDATE neon_charge SET created_at = now() - interval '6 minutes' WHERE id=$1", charge)
        await spark_ledger.sweep(self.pool)
        self.assertEqual(await self.balance(), 10)
        paid = await self.con.fetchval("SELECT paid FROM neon_charge WHERE id=$1", charge)
        self.assertEqual(paid, 0)


if __name__ == "__main__":
    unittest.main()
