"""Регрессия авторизации и кредитов при отказе PostgreSQL. Рабочая база не используется."""
import asyncio
import json
import os
import unittest

import asyncpg
from starlette.requests import Request

os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ["DATABASE_URL"] = ""
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ["APP_SECRET"] = "isolated-auth-secret"
os.environ["SITE_SESSION_REVOCATION"] = "0"
os.environ["REQUIRE_TOKEN"] = "0"

import main
import site_session

DSN = os.environ.get("AUTH_TEST_DSN") or (
    "postgresql:///genrefund?host=/var/run/postgresql&user=ubuntu"
    "&options=-csearch_path%3Daudit_stage1"
)
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

EMAIL = "auth-outage@example.invalid"
PASSWORD = "correct-horse"


async def make_request(path, body=None, token=None):
    payload = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", ("Bearer " + token).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST" if body is not None else "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request(scope, receive)


def status_of(result):
    return getattr(result, "status_code", 200)


def body_of(result):
    if hasattr(result, "body"):
        return json.loads(result.body)
    return result


class AuthFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.saved = {
            "pool": main.db_pool,
            "migrated": main.DB_MIGRATED,
            "url": main.DATABASE_URL,
            "script": main.GOOGLE_SCRIPT_URL,
            "secret": main.APP_SECRET,
            "require": main.REQUIRE_TOKEN,
            "revoke": main.SESSION_REVOCATION_ENABLED,
            "registry": main._session_registry,
            "script_call": main.script_call,
        }
        main.APP_SECRET = "isolated-auth-secret"
        main.REQUIRE_TOKEN = False
        main.SESSION_REVOCATION_ENABLED = False
        main._session_registry = None
        main.GOOGLE_SCRIPT_URL = None
        main.db_pool = None
        main.DB_MIGRATED = False
        main.DATABASE_URL = "postgresql://isolated-db-down"
        main.tg_notify = lambda text: None

    async def asyncTearDown(self):
        main.db_pool = self.saved["pool"]
        main.DB_MIGRATED = self.saved["migrated"]
        main.DATABASE_URL = self.saved["url"]
        main.GOOGLE_SCRIPT_URL = self.saved["script"]
        main.APP_SECRET = self.saved["secret"]
        main.REQUIRE_TOKEN = self.saved["require"]
        main.SESSION_REVOCATION_ENABLED = self.saved["revoke"]
        main._session_registry = self.saved["registry"]
        main.script_call = self.saved["script_call"]

    async def test_missing_token_rejected_when_flags_are_off(self):
        main.DATABASE_URL = ""
        self.assertFalse(await main.is_authorized(EMAIL, None))
        self.assertFalse(await main.is_authorized(EMAIL, "broken"))

    async def test_database_outage_returns_503_and_issues_no_token(self):
        request = await make_request("/api/auth", {"email": EMAIL, "password": "wrong-password"})
        result = await main.authenticate_user(request)
        self.assertEqual(status_of(result), 503)
        self.assertNotIn("token", body_of(result))
        forgot = await main.auth_forgot(await make_request("/api/auth/forgot", {"email": EMAIL}))
        self.assertEqual(status_of(forgot), 503)
        reset = await main.auth_reset(await make_request("/api/auth/reset", {"token": "reset-token", "password": "new-password"}))
        self.assertEqual(status_of(reset), 503)
        saved_shop, saved_secret = main.YOOKASSA_SHOP_ID, main.YOOKASSA_SECRET_KEY
        main.YOOKASSA_SHOP_ID, main.YOOKASSA_SECRET_KEY = "isolated-shop", "isolated-secret"
        try:
            payment = await main.create_payment(await make_request("/api/create-payment", {"email": EMAIL, "amount": 250}))
        finally:
            main.YOOKASSA_SHOP_ID, main.YOOKASSA_SECRET_KEY = saved_shop, saved_secret
        self.assertEqual(status_of(payment), 503)
        self.assertFalse(body_of(payment).get("success"))

    async def test_database_outage_does_not_invent_credits(self):
        deducted = await main.check_and_deduct_credits(EMAIL, 1)
        self.assertEqual(deducted, {"success": False, "credits": 0, "error": True})
        balance = await main.check_and_deduct_credits(EMAIL, 0)
        self.assertFalse(balance.get("success"))
        self.assertNotEqual(balance.get("credits"), 999)
        request = await make_request("/api/account/" + EMAIL, token="anything")
        with self.assertRaises(main.SessionUnavailable) as account_down:
            await main.account_info(EMAIL, request)
        self.assertEqual(account_down.exception.status_code, 503)
        request = await make_request("/api/balance/" + EMAIL, token="anything")
        with self.assertRaises(main.SessionUnavailable) as balance_down:
            await main.get_balance(EMAIL, request)
        self.assertEqual(balance_down.exception.status_code, 503)
        handled = await main.session_unavailable(request, balance_down.exception)
        self.assertEqual(handled.status_code, 503)

    async def test_missing_script_does_not_accept_any_password(self):
        main.DATABASE_URL = ""
        main.GOOGLE_SCRIPT_URL = None
        request = await make_request("/api/auth", {"email": EMAIL, "password": "wrong-password"})
        result = await main.authenticate_user(request)
        self.assertFalse(body_of(result).get("success"))
        self.assertNotIn("token", body_of(result))
        deducted = await main.check_and_deduct_credits(EMAIL, 0)
        self.assertTrue(deducted.get("error"))
        self.assertNotEqual(deducted.get("credits"), 999)

    async def test_script_auth_issues_token_only_after_script_success(self):
        main.DATABASE_URL = ""
        main.GOOGLE_SCRIPT_URL = "https://example.invalid/script"

        async def reject(payload):
            return {"success": False, "error": "Неверный пароль"}

        main.script_call = reject
        request = await make_request("/api/auth", {"email": EMAIL, "password": "wrong-password"})
        rejected = body_of(await main.authenticate_user(request))
        self.assertFalse(rejected.get("success"))
        self.assertNotIn("token", rejected)

        async def accept(payload):
            return {"success": True}

        main.script_call = accept
        request = await make_request("/api/auth", {"email": EMAIL, "password": PASSWORD})
        accepted = body_of(await main.authenticate_user(request))
        self.assertTrue(accepted.get("success"))
        self.assertTrue(accepted.get("token"))
        self.assertEqual(site_session.subject(accepted["token"], main.APP_SECRET), EMAIL)


class AuthPostgresRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.admin = await asyncpg.connect(
            "postgresql:///genrefund?host=/var/run/postgresql&user=ubuntu", timeout=10)
        await self.admin.execute("DROP SCHEMA IF EXISTS audit_stage1 CASCADE")
        await self.admin.execute("CREATE SCHEMA audit_stage1")
        self.con = await asyncpg.connect(DSN, timeout=10)
        await self.con.execute(main.SCHEMA_SQL)
        await self.con.execute(
            "INSERT INTO settings(key, value) VALUES('migrated','1'), ('app_secret','isolated-auth-secret')")
        await self.con.execute(
            "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,40)",
            EMAIL, main.hash_password(PASSWORD))
        self.saved = {
            "pool": main.db_pool,
            "migrated": main.DB_MIGRATED,
            "url": main.DATABASE_URL,
            "script": main.GOOGLE_SCRIPT_URL,
            "secret": main.APP_SECRET,
            "require": main.REQUIRE_TOKEN,
            "revoke": main.SESSION_REVOCATION_ENABLED,
            "registry": main._session_registry,
            "retry": main._db_retry_task,
            "delay": main._DB_CONNECT_RETRY_SEC,
        }
        main.DATABASE_URL = DSN
        main.GOOGLE_SCRIPT_URL = "https://example.invalid/script"
        main.APP_SECRET = ""
        main.REQUIRE_TOKEN = False
        main.SESSION_REVOCATION_ENABLED = False
        main._session_registry = None
        main.db_pool = None
        main.DB_MIGRATED = False
        main.tg_notify = lambda text: None
        self.assertTrue(await main._open_database())

    async def asyncTearDown(self):
        if main.db_pool is not None and main.db_pool is not self.saved["pool"]:
            await main.db_pool.close()
        main.db_pool = self.saved["pool"]
        main.DB_MIGRATED = self.saved["migrated"]
        main.DATABASE_URL = self.saved["url"]
        main.GOOGLE_SCRIPT_URL = self.saved["script"]
        main.APP_SECRET = self.saved["secret"]
        main.REQUIRE_TOKEN = self.saved["require"]
        main.SESSION_REVOCATION_ENABLED = self.saved["revoke"]
        main._session_registry = self.saved["registry"]
        main._DB_CONNECT_RETRY_SEC = self.saved["delay"]
        await self.con.close()
        await self.admin.execute("DROP SCHEMA IF EXISTS audit_stage1 CASCADE")
        await self.admin.close()

    async def login(self, password):
        request = await make_request("/api/auth", {"email": EMAIL, "password": password})
        return await main.authenticate_user(request)

    async def test_session_survives_outage_and_works_after_reconnect(self):
        wrong = body_of(await self.login("wrong-password"))
        self.assertFalse(wrong.get("success"))
        self.assertNotIn("token", wrong)

        opened = body_of(await self.login(PASSWORD))
        self.assertTrue(opened.get("success"))
        token = opened["token"]
        self.assertTrue(await main.is_authorized(EMAIL, token))
        self.assertFalse(await main.is_authorized(EMAIL, None))
        request = await make_request("/api/balance/" + EMAIL)
        denied = await main.get_balance(EMAIL, request)
        self.assertEqual(status_of(denied), 401)
        request = await make_request("/api/balance/" + EMAIL, token=token)
        balance = body_of(await main.get_balance(EMAIL, request))
        self.assertEqual(balance.get("credits"), 40)

        await main.db_pool.close()
        main.db_pool = None
        request = await make_request("/api/auth", {"email": EMAIL, "password": PASSWORD})
        down = await main.authenticate_user(request)
        self.assertEqual(status_of(down), 503)
        self.assertNotIn("token", body_of(down))
        with self.assertRaises(main.SessionUnavailable):
            await main.is_authorized(EMAIL, token)
        request = await make_request("/api/balance/" + EMAIL, token=token)
        with self.assertRaises(main.SessionUnavailable) as balance_down:
            await main.get_balance(EMAIL, request)
        self.assertEqual(balance_down.exception.status_code, 503)
        deducted = await main.check_and_deduct_credits(EMAIL, 5)
        self.assertTrue(deducted.get("error"))
        self.assertNotEqual(deducted.get("credits"), 999)

        self.assertTrue(await main._open_database())
        self.assertTrue(await main.is_authorized(EMAIL, token))
        request = await make_request("/api/balance/" + EMAIL, token=token)
        restored = body_of(await main.get_balance(EMAIL, request))
        self.assertEqual(restored.get("credits"), 40)
        again = body_of(await self.login(PASSWORD))
        self.assertTrue(again.get("token"))

    async def test_startup_outage_then_retry_restores_login(self):
        if main.db_pool is not None:
            await main.db_pool.close()
            main.db_pool = None
        main.DB_MIGRATED = False
        main.APP_SECRET = ""
        main.DATABASE_URL = "postgresql://ubuntu@127.0.0.1:1/genrefund"
        main._DB_CONNECT_RETRY_SEC = 1
        await main.db_startup()
        self.assertIsNone(main.db_pool)
        request = await make_request("/api/auth", {"email": EMAIL, "password": PASSWORD})
        self.assertEqual(status_of(await main.authenticate_user(request)), 503)

        main.DATABASE_URL = DSN
        for _ in range(20):
            if main.db_pool is not None and main.db_ready():
                break
            await asyncio.sleep(0.3)
        self.assertTrue(main.db_ready())
        opened = body_of(await self.login(PASSWORD))
        self.assertTrue(opened.get("success"))
        self.assertTrue(await main.is_authorized(EMAIL, opened["token"]))
        if main._db_retry_task is not None:
            main._db_retry_task.cancel()


if __name__ == "__main__":
    unittest.main()
