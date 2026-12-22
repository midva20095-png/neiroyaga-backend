"""Повтор переноса из кабинета не списывает кредиты второй раз. Рабочая база и бот не вызываются."""
import json
import os
import unittest
from contextlib import asynccontextmanager

import asyncpg
from starlette.requests import Request

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ["SITE_TRANSFER_KEY"] = "isolated-transfer-key"
os.environ["APP_SECRET"] = "isolated-transfer-secret"

import main
import site_session

DSN = os.environ.get("TRANSFER_TEST_DSN") or (
    "postgresql:///genrefund?host=/var/run/postgresql&user=ubuntu"
    "&options=-csearch_path%3Dtransfer_stage2"
)
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

EMAIL = "transfer-stage2@example.invalid"
SECRET = "isolated-transfer-secret"


class Pool:
    def __init__(self, con):
        self.con = con

    @asynccontextmanager
    async def acquire(self):
        yield self.con

    async def fetchval(self, query, *args):
        return await self.con.fetchval(query, *args)


class BotResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.content = json.dumps(body).encode() if body is not None else b""

    def json(self):
        return self._body


async def make_request(body):
    payload = json.dumps(body).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/cabinet/transfer-to-bot",
        "raw_path": b"/api/cabinet/transfer-to-bot",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request(scope, receive)


class CabinetTransferPostgres(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.con = await asyncpg.connect(DSN, timeout=10, command_timeout=10)
        await self.con.execute("DROP SCHEMA IF EXISTS transfer_stage2 CASCADE; CREATE SCHEMA transfer_stage2;")
        await self.con.execute("SET search_path TO transfer_stage2")
        await self.con.execute(main.SCHEMA_SQL)
        self.pool = Pool(self.con)
        self.saved = {
            "pool": main.db_pool,
            "migrated": main.DB_MIGRATED,
            "url": main.DATABASE_URL,
            "secret": main.APP_SECRET,
            "revoke": main.SESSION_REVOCATION_ENABLED,
            "registry": main._session_registry,
            "pull": main._pull_table_ready,
            "bot": main._bot_credit,
        }
        main.db_pool = self.pool
        main.DB_MIGRATED = True
        main.DATABASE_URL = DSN
        main.APP_SECRET = SECRET
        main.SESSION_REVOCATION_ENABLED = False
        main._session_registry = None
        main._pull_table_ready = False
        main.GOOGLE_SCRIPT_URL = None
        await self.con.execute(
            "INSERT INTO users (email, password_hash, credits, session_generation) VALUES ($1,$2,$3,0)",
            EMAIL, "unused", 40)
        self.token = site_session.issue(EMAIL, SECRET, 3600, generation=0)
        self.bot_calls = []

    async def asyncTearDown(self):
        main.db_pool = self.saved["pool"]
        main.DB_MIGRATED = self.saved["migrated"]
        main.DATABASE_URL = self.saved["url"]
        main.APP_SECRET = self.saved["secret"]
        main.SESSION_REVOCATION_ENABLED = self.saved["revoke"]
        main._session_registry = self.saved["registry"]
        main._pull_table_ready = self.saved["pull"]
        main._bot_credit = self.saved["bot"]
        await self.con.close()

    def stub_bot(self, handler):
        def fake(payload, key):
            self.bot_calls.append(dict(payload))
            return handler(payload)
        main._bot_credit = fake

    async def balance(self):
        return int(await self.con.fetchval("SELECT credits FROM users WHERE email=$1", EMAIL) or 0)

    async def transfer(self, transfer_id, credits=10, telegram="12345"):
        body = {"email": EMAIL, "token": self.token, "credits": credits, "telegram": telegram}
        if transfer_id is not None:
            body["transferId"] = transfer_id
        return await main.cabinet_transfer_to_bot(await make_request(body))

    async def test_same_transfer_id_debits_once(self):
        self.stub_bot(lambda payload: BotResponse(200, {"ok": True, "balance": 10, "telegram": payload["telegram"]}))
        first = await self.transfer("transfer-aaa-1")
        second = await self.transfer("transfer-aaa-1")
        self.assertTrue(first.get("ok"))
        self.assertTrue(second.get("ok"))
        self.assertEqual(await self.balance(), 30)
        self.assertEqual(len(self.bot_calls), 2)
        self.assertEqual(self.bot_calls[0]["transferId"], "transfer-aaa-1")
        self.assertEqual(self.bot_calls[1]["transferId"], "transfer-aaa-1")

    async def test_timeout_keeps_debit_and_retry_does_not_debit_again(self):
        def timeout(_payload):
            raise TimeoutError("bot silent")
        self.stub_bot(timeout)
        pending = await self.transfer("transfer-bbb-2")
        self.assertFalse(pending.get("ok"))
        self.assertTrue(pending.get("pending"))
        self.assertEqual(await self.balance(), 30)
        self.stub_bot(lambda payload: BotResponse(200, {"ok": True, "balance": 10, "telegram": "12345"}))
        done = await self.transfer("transfer-bbb-2")
        self.assertTrue(done.get("ok"))
        self.assertEqual(await self.balance(), 30)
        self.assertEqual(done.get("credits"), 30)

    async def test_confirmed_refusal_refunds_once(self):
        self.stub_bot(lambda _payload: BotResponse(400, {"ok": False, "error": "Такого аккаунта в боте нет."}))
        refused = await self.transfer("transfer-ccc-3")
        self.assertFalse(refused.get("ok"))
        self.assertFalse(refused.get("pending"))
        self.assertEqual(await self.balance(), 40)
        again = await self.transfer("transfer-ccc-3")
        self.assertFalse(again.get("ok"))
        self.assertEqual(again.get("error"), "Этот перевод уже отменён")
        self.assertEqual(await self.balance(), 40)
        self.assertEqual(len(self.bot_calls), 1)

    async def test_server_error_does_not_refund(self):
        self.stub_bot(lambda _payload: BotResponse(500, {"ok": False, "error": "Не удалось начислить кредиты в бот"}))
        pending = await self.transfer("transfer-ddd-4")
        self.assertTrue(pending.get("pending"))
        self.assertEqual(await self.balance(), 30)

    async def test_reused_id_with_other_amount_is_rejected(self):
        self.stub_bot(lambda payload: BotResponse(200, {"ok": True, "balance": 10}))
        await self.transfer("transfer-eee-5", credits=10)
        rejected = await self.transfer("transfer-eee-5", credits=5)
        self.assertFalse(rejected.get("ok"))
        self.assertEqual(rejected.get("error"), "Этот перевод уже использован")
        self.assertEqual(await self.balance(), 30)

    async def test_missing_transfer_id_keeps_legacy_refund(self):
        self.stub_bot(lambda _payload: BotResponse(500, {"ok": False, "error": "бот молчит"}))
        failed = await self.transfer(None)
        self.assertFalse(failed.get("ok"))
        self.assertFalse(failed.get("pending"))
        self.assertEqual(await self.balance(), 40)
