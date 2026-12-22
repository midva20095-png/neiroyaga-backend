"""Isolated PostgreSQL checks for payment quotes. No production database and no YooKassa calls."""
import asyncio
import json
import os
import unittest
import uuid
from decimal import Decimal
from contextlib import asynccontextmanager

import asyncpg
from fastapi.responses import JSONResponse

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("TG_ADMIN_CHAT", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)

import main
import site_session


DSN = os.environ.get("PAYMENT_TEST_DSN", "")
AUTH_SECRET = "isolated-payment-secret"
OLD_SCHEMA = """
CREATE TABLE users (
    email TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    credits INTEGER NOT NULL DEFAULT 0 CHECK (credits >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE payments (
    payment_id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    amount_rub NUMERIC,
    credits INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


class Down:
    def acquire(self):
        raise OSError("postgres unavailable")


class Yoo:
    def __init__(self):
        self.created = {}
        self.calls = 0

    def __call__(self, method, url, **kwargs):
        self.calls += 1
        if not str(url).startswith("https://api.yookassa.ru/"):
            raise AssertionError(url)
        if method == "POST":
            payment_id = "pay_" + uuid.uuid4().hex
            self.created[payment_id] = kwargs["json"]
            return Json({"id": payment_id, "status": "pending",
                         "confirmation": {"confirmation_url": "https://pay.example/isolated"}})
        payment_id = str(url).rsplit("/", 1)[-1]
        body = self.created[payment_id]
        return Json({"id": payment_id, "status": "succeeded", "paid": True,
                     "amount": body["amount"], "metadata": body["metadata"]})


class Json:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class Request:
    def __init__(self, payload):
        self.payload = payload
        self.headers = {}
        self.query_params = {}

    async def json(self):
        return self.payload


def payment_request(payload):
    body = dict(payload)
    email = str(body.get("email") or "").strip().lower()
    if email and "token" not in body:
        body["token"] = site_session.issue(email, AUTH_SECRET, 3600)
    return Request(body)


def unpack(result):
    if isinstance(result, JSONResponse):
        return result.status_code, json.loads(result.body)
    return 200, result


class PaymentQuotePostgres(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        if not DSN:
            raise unittest.SkipTest("PAYMENT_TEST_DSN unavailable")
        cls.evidence = []

    async def asyncSetUp(self):
        self.con = await asyncpg.connect(DSN, timeout=10, command_timeout=10)
        await self.con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        await self.con.execute(OLD_SCHEMA)
        await self.con.execute(
            "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,0)",
            "legacy@example.invalid", "isolated")
        await self.con.execute(
            "INSERT INTO payments(payment_id, email, amount_rub, credits) VALUES($1,$2,$3,$4)",
            "old-settled", "legacy@example.invalid", 250, 250)
        self.pool = Pool(self.con)
        self.yoo = Yoo()
        self.mails = []
        main.db_pool = self.pool
        main.DB_MIGRATED = True
        main.DATABASE_URL = DSN
        main.APP_SECRET = AUTH_SECRET
        main.SESSION_REVOCATION_ENABLED = False
        main.YOOKASSA_SHOP_ID = "isolated-shop"
        main.YOOKASSA_SECRET_KEY = "isolated-secret"
        main.GOOGLE_SCRIPT_URL = None
        main.processed_payments.clear()
        main._yookassa_request = self.yoo
        main.tg_notify = lambda text: None
        main._script_mail = lambda *args: self.mails.append(args)
        self.packs = dict(main.PUBLIC_PACKS)
        self.payment_packages = dict(main.PAYMENT_PACKAGES)

    async def asyncTearDown(self):
        main.PUBLIC_PACKS = self.packs
        main.PAYMENT_PACKAGES = self.payment_packages
        main.db_pool = None
        main.DB_MIGRATED = False
        main.DATABASE_URL = ""
        main.YOOKASSA_SHOP_ID = ""
        main.YOOKASSA_SECRET_KEY = ""
        await self.con.close()

    def record(self, name, ok, detail):
        state = "PASS" if ok else "FAIL"
        self.evidence.append((name, state, detail))
        print(f"{state} {name}: {detail}")
        if not ok:
            self.fail(f"{name}: {detail}")

    async def test_01_schema_keeps_old_payments(self):
        await self.con.execute(main.SCHEMA_SQL)
        await self.con.execute(main.SCHEMA_SQL)
        quotes = await self.con.fetchval("SELECT to_regclass('public.payment_quotes')")
        reconcile = await self.con.fetchval("SELECT to_regclass('public.payment_reconcile')")
        old = await self.con.fetchrow("SELECT email, credits FROM payments WHERE payment_id='old-settled'")
        columns = await self.con.fetch(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='payment_quotes' ORDER BY ordinal_position")
        self.record(
            "schema",
            quotes == "payment_quotes" and reconcile == "payment_reconcile" and old["credits"] == 250
            and old["email"] == "legacy@example.invalid" and len(columns) == 7,
            f"quotes={quotes} reconcile={reconcile} old={dict(old) if old else None} columns={[dict(c) for c in columns]}")

    async def test_02_legacy_payment_without_quote_uses_current_price(self):
        await self.con.execute(main.SCHEMA_SQL)
        self.yoo.created["legacy-500"] = {
            "amount": {"value": "500.00", "currency": "RUB"},
            "metadata": {"email": "Legacy@Example.invalid", "credits": "999999", "gift": "0", "vip": "0"},
        }
        status, body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": "legacy-500"}})))
        credits = await self.con.fetchval("SELECT credits FROM users WHERE email='legacy@example.invalid'")
        quote = await self.con.fetchval("SELECT COUNT(*) FROM payment_quotes WHERE payment_id='legacy-500'")
        paid = await self.con.fetchrow("SELECT credits FROM payments WHERE payment_id='legacy-500'")
        self.record(
            "legacy-without-quote",
            status == 200 and body == {"status": "ok"} and credits == 525 and quote == 0 and paid["credits"] == 525,
            f"status={status} body={body} balance={credits} quote_rows={quote} payment={dict(paid) if paid else None}")

    async def test_03_unknown_legacy_amount_is_saved_not_credited(self):
        await self.con.execute(main.SCHEMA_SQL)
        self.yoo.created["legacy-777"] = {
            "amount": {"value": "777.00", "currency": "RUB"},
            "metadata": {"email": "legacy@example.invalid", "credits": "999999"},
        }
        status, body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": "legacy-777"}})))
        again, again_body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": "legacy-777"}})))
        credits = await self.con.fetchval("SELECT credits FROM users WHERE email='legacy@example.invalid'")
        row = await self.con.fetchrow("SELECT email, amount_rub::text, reason FROM payment_reconcile WHERE payment_id='legacy-777'")
        payment = await self.con.fetchval("SELECT COUNT(*) FROM payments WHERE payment_id='legacy-777'")
        self.record(
            "legacy-unknown-amount",
            status == 200 and body == {"status": "ok"} and again == 200 and credits == 0 and payment == 0
            and dict(row) == {"email": "legacy@example.invalid", "amount_rub": "777.00", "reason": "сумма не совпала с сохранённым заказом"},
            f"status={status}/{again} balance={credits} reconcile={dict(row) if row else None} payments={payment}")

    async def test_04_database_down_does_not_confirm(self):
        await self.con.execute(main.SCHEMA_SQL)
        calls_before = self.yoo.calls
        main.DB_MIGRATED = False
        status, body = unpack(await main.create_payment(payment_request({"email": "buyer@example.invalid", "amount": 250})))
        refused = status == 503 and body.get("success") is False and "confirmation_url" not in body and self.yoo.calls == calls_before
        main.DB_MIGRATED = True
        main.db_pool = Down()
        status_down, body_down = unpack(await main.create_payment(payment_request({"email": "buyer@example.invalid", "amount": 250})))
        saved = await self.con.fetchval("SELECT COUNT(*) FROM payment_quotes")
        create_down = status_down == 503 and body_down.get("success") is False and "confirmation_url" not in body_down and saved == 0
        self.yoo.created["down-webhook"] = {
            "amount": {"value": "250.00", "currency": "RUB"},
            "metadata": {"email": "legacy@example.invalid", "credits": 250, "gift": "0", "vip": "0"},
        }
        hook_status, hook_body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": "down-webhook"}})))
        balance = await self.con.fetchval("SELECT credits FROM users WHERE email='legacy@example.invalid'")
        remembered = "down-webhook" in main.processed_payments
        main.db_pool = self.pool
        retry_status, retry_body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": "down-webhook"}})))
        balance_after = await self.con.fetchval("SELECT credits FROM users WHERE email='legacy@example.invalid'")
        self.record(
            "postgres-unavailable",
            refused and create_down and hook_status == 500 and hook_body == {"status": "retry"} and balance == 0
            and not remembered and retry_status == 200 and balance_after == 250,
            f"refused={body} create_down={body_down} hook={hook_status}:{hook_body} retry={retry_status}:{retry_body} "
            f"balance={balance}->{balance_after} remembered={remembered}")

    async def test_05_order_credit_duplicate_and_restart(self):
        await self.con.execute(main.SCHEMA_SQL)
        await self.user("buyer@example.invalid")
        status, body = unpack(await main.create_payment(payment_request({"email": "Buyer@Example.invalid", "amount": 250})))
        payment_id = next(iter(self.yoo.created))
        quote = await self.con.fetchrow(
            "SELECT email, amount_rub, credits, gift, vip FROM payment_quotes WHERE payment_id=$1", payment_id)
        main.PUBLIC_PACKS = {250.0: 1}
        main.PAYMENT_PACKAGES = {250.0: 1}
        paid, paid_body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": payment_id}})))
        second, _ = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": payment_id}})))
        main.processed_payments.clear()
        third, _ = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": payment_id}})))
        balance = await self.con.fetchval("SELECT credits FROM users WHERE email='buyer@example.invalid'")
        rows = await self.con.fetchval("SELECT COUNT(*) FROM payments WHERE payment_id=$1", payment_id)
        self.record(
            "order-credit-duplicate-restart",
            status == 200 and body["success"] is True and body["confirmation_url"] == "https://pay.example/isolated"
            and quote["email"] == "buyer@example.invalid" and Decimal(quote["amount_rub"]) == Decimal("250.00")
            and quote["credits"] == 250 and quote["gift"] == 0 and quote["vip"] == 0
            and paid == 200 and paid_body == {"status": "ok"} and second == 200 and third == 200
            and balance == 250 and rows == 1,
            f"create={body} quote={dict(quote) if quote else None} paid={paid_body} duplicate={second} restart={third} "
            f"balance={balance} payment_rows={rows}")

    async def test_07_paid_amount_must_match_saved_order(self):
        await self.con.execute(main.SCHEMA_SQL)
        await self.user("buyer@example.invalid")
        await self.con.execute(
            "INSERT INTO payment_quotes(payment_id, email, amount_rub, credits, gift, vip) "
            "VALUES('mismatch-1','buyer@example.invalid',500,525,0,0)")
        self.yoo.created["mismatch-1"] = {
            "amount": {"value": "900.00", "currency": "RUB"},
            "metadata": {"email": "buyer@example.invalid", "credits": "999999", "gift": "0", "vip": "0"},
        }
        status, body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": "mismatch-1"}})))
        balance = await self.balance("buyer@example.invalid")
        reason = await self.con.fetchval("SELECT reason FROM payment_reconcile WHERE payment_id='mismatch-1'")
        payments = await self.con.fetchval("SELECT COUNT(*) FROM payments WHERE payment_id='mismatch-1'")
        self.record(
            "quote-amount-mismatch",
            status == 200 and body == {"status": "ok"} and balance == 0 and payments == 0
            and reason == "сумма не совпала с сохранённым заказом",
            f"status={status} body={body} balance={balance} payments={payments} reason={reason}")

    async def test_06_regular_vip_gift_promo_referral(self):
        await self.con.execute(main.SCHEMA_SQL)
        await self.user("regular@example.invalid")
        await self.user("vip@example.invalid")
        await self.user("gift@example.invalid")
        await self.user("promo@example.invalid")
        await self.user("friend@example.invalid")
        await self.user("inviter@example.invalid")
        await self.con.execute(
            "INSERT INTO pending_bonus(email, code, percent, expires_at) VALUES($1,$2,10, now() + interval '1 day')",
            "promo@example.invalid", "ISOLATED10")
        await self.con.execute(
            "INSERT INTO referrals(invitee, inviter, code) VALUES($1,$2,$3)",
            "friend@example.invalid", "inviter@example.invalid", "YAGA-TEST1")

        regular = await self.pay("regular@example.invalid", 500)
        vip = await self.pay("vip@example.invalid", 5000)
        gift = await self.pay("gift@example.invalid", 1000, gift=True)
        promo = await self.pay("promo@example.invalid", 1000)
        referral = await self.pay("friend@example.invalid", 1000)

        regular_balance = await self.balance("regular@example.invalid")
        vip_balance = await self.balance("vip@example.invalid")
        vip_until = await self.con.fetchval("SELECT until FROM vip_subs WHERE email='vip@example.invalid'")
        gift_balance = await self.balance("gift@example.invalid")
        certificate = await self.con.fetchrow(
            "SELECT credits, used_by FROM gift_certs WHERE buyer='gift@example.invalid' AND payment_id=$1", gift)
        promo_balance = await self.balance("promo@example.invalid")
        promo_left = await self.con.fetchval("SELECT COUNT(*) FROM pending_bonus WHERE email='promo@example.invalid'")
        friend_balance = await self.balance("friend@example.invalid")
        inviter_balance = await self.balance("inviter@example.invalid")
        rewarded = await self.con.fetchrow(
            "SELECT rewarded, reward, inviter_reward FROM referrals WHERE invitee='friend@example.invalid'")
        pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        if pending:
            await asyncio.gather(*pending)
        kinds = await self.con.fetch(
            "SELECT email, kind, delta FROM transactions ORDER BY email, kind, delta")
        self.record(
            "regular-vip-gift-promo-referral",
            regular_balance == 525 and vip_balance == 5500 and vip_until is not None
            and gift_balance == 0 and certificate["credits"] == 1060 and certificate["used_by"] is None
            and promo_balance == 1166 and promo_left == 0
            and friend_balance == 1110 and inviter_balance == 50
            and rewarded["rewarded"] is True and rewarded["reward"] == 50 and rewarded["inviter_reward"] == 50
            and len(self.mails) == 1,
            f"regular={regular_balance} vip={vip_balance} until={vip_until} gift={gift_balance} cert={dict(certificate) if certificate else None} "
            f"promo={promo_balance} pending={promo_left} friend={friend_balance} inviter={inviter_balance} "
            f"referral={dict(rewarded) if rewarded else None} mail={len(self.mails)} "
            f"transactions={[dict(row) for row in kinds]}")

    async def user(self, email):
        await self.con.execute(
            "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,0) ON CONFLICT DO NOTHING",
            email, "isolated")

    async def balance(self, email):
        return await self.con.fetchval("SELECT credits FROM users WHERE email=$1", email)

    async def pay(self, email, amount, gift=False):
        before = set(self.yoo.created)
        payload = {"email": email, "amount": amount}
        if gift:
            payload["gift"] = True
        status, body = unpack(await main.create_payment(payment_request(payload)))
        if status != 200 or body.get("success") is not True:
            raise AssertionError(body)
        payment_id = next(iter(set(self.yoo.created) - before))
        status, body = unpack(await main.yookassa_webhook(Request({"event": "payment.succeeded", "object": {"id": payment_id}})))
        if status != 200 or body != {"status": "ok"}:
            raise AssertionError((status, body))
        return payment_id


class Pool:
    def __init__(self, con):
        self.con = con

    async def fetchval(self, query, *args):
        return await self.con.fetchval(query, *args)

    @asynccontextmanager
    async def acquire(self):
        yield self.con


if __name__ == "__main__":
    unittest.main(verbosity=2)
