import os
import unittest
import uuid

os.environ.pop("SUPPORT_KB_ENABLED", None)
os.environ.pop("SUPPORT_KB_PUBLISH_REVISION", None)
os.environ["SUPPORT_ARCHIVE_V2_ENABLED"] = "0"
os.environ["SUPPORT_ARCHIVE_V2_MEMORY"] = "0"

import support_archive
import support_kb
import support_http

_PG_POOL = support_http._pg_pool
_ACCOUNT_OWNER = support_http._account_owner


def publish():
    os.environ["SUPPORT_KB_ENABLED"] = "1"
    os.environ["SUPPORT_KB_PUBLISH_REVISION"] = support_kb.source()["revision"]


class KnowledgeTest(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("SUPPORT_KB_ENABLED", None)
        os.environ.pop("SUPPORT_KB_PUBLISH_REVISION", None)

    def test_pack_shape(self):
        info = support_kb.validate()
        self.assertEqual(info["articles"], 33)
        self.assertNotIn("money-move", [a["id"] for a in support_kb.source()["articles"]])
        self.assertFalse((support_kb.PACK / "images/cab-move.png").is_file())
        self.assertEqual(info["categories"], 7)
        self.assertEqual(info["status"], "published")
        titles = " ".join(a["title"] for a in support_kb.source()["articles"])
        self.assertNotIn("больше не открывается", titles)
        self.assertNotIn("Сообщество", [c["title"] for c in support_kb.source()["categories"]])
        self.assertNotIn("Игры", [c["title"] for c in support_kb.source()["categories"]])
        notes = next(a for a in support_kb.source()["articles"] if a["id"] == "social-notes")
        self.assertEqual(notes["category"], "account")
        invite = next(a for a in support_kb.source()["articles"] if a["id"] == "account-ref")
        self.assertEqual(invite["steps"][0]["image"], "images/cab-ref.png")
        self.assertTrue((support_kb.PACK / "images/cab-ref.png").is_file())

    def test_draft_stays_hidden(self):
        self.assertFalse(support_kb.is_public())
        self.assertEqual(support_kb.articles_payload()["articles"], [])
        self.assertIsNone(support_kb.article_payload("money-missing"))
        self.assertIsNone(support_kb.asset_file("home.png"))
        self.assertFalse(support_kb.feedback("money-missing"))

    def test_search_finds_known_topics(self):
        publish()
        missing = support_kb.search("не пришли кредиты")
        self.assertEqual(missing["results"][0]["id"], "money-missing")
        self.assertLessEqual(len(missing["results"]), 5)
        reset = support_kb.search("забыл пароль")
        self.assertTrue(reset["confident"])
        self.assertEqual(reset["results"][0]["id"], "account-reset")
        self.assertEqual(support_kb.search("абракадабра")["results"], [])
        picture = support_kb.search("как сделать картинку")
        self.assertEqual(picture["results"][0]["id"], "studio-image")

    def test_article_links_and_steps(self):
        publish()
        body = support_kb.article_payload("money-pay")
        self.assertTrue(body["article"]["url"].startswith("https://babayagaland.ru/"))
        self.assertGreaterEqual(len(body["article"]["steps"]), 3)
        self.assertTrue(support_kb.asset_file("cab-wallet.png").is_file())
        self.assertIsNone(support_kb.asset_file("../main.py"))
        self.assertTrue(support_kb.feedback("money-pay"))

    def test_routes_when_flag_off(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        self.assertEqual(client.get("/api/support/kb/categories").status_code, 404)
        self.assertEqual(client.get("/api/support/kb/search", params={"q": "баланс"}).status_code, 404)
        self.assertEqual(client.post("/api/support/v2/guest-session").status_code, 404)

    def test_published_route_has_no_draft_body_before_flag(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        os.environ["SUPPORT_KB_ENABLED"] = "1"
        hidden = client.get("/api/support/kb/articles/money-missing")
        self.assertEqual(hidden.status_code, 404)
        publish()
        shown = client.get("/api/support/kb/articles/money-missing")
        self.assertEqual(shown.status_code, 200)
        self.assertNotIn("<script", shown.text)


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        support_archive.reset_memory()
        os.environ["SUPPORT_ARCHIVE_V2_ENABLED"] = "1"
        os.environ["SUPPORT_ARCHIVE_V2_MEMORY"] = "1"

    def tearDown(self):
        os.environ["SUPPORT_ARCHIVE_V2_ENABLED"] = "0"
        os.environ["SUPPORT_ARCHIVE_V2_MEMORY"] = "0"
        os.environ.pop("SUPPORT_ARCHIVE_V2_DELIVER", None)
        os.environ.pop("SUPPORT_ATTACHMENT_DIR", None)
        support_archive.telegram_sender = None
        support_http._pg_pool = _PG_POOL
        support_http._account_owner = _ACCOUNT_OWNER

    def test_guest_cannot_read_another_case(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        first = client.post("/api/support/v2/guest-session").json()
        second = client.post("/api/support/v2/guest-session").json()
        message_id = str(uuid.uuid4())
        saved = client.post(
            "/api/support/v2/messages",
            headers={"Authorization": "Guest " + first["session_id"] + "." + first["secret"]},
            json={"case_id": first["case_id"], "client_message_id": message_id, "body": "Где мои работы?"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["created"])
        again = client.post(
            "/api/support/v2/messages",
            headers={"Authorization": "Guest " + first["session_id"] + "." + first["secret"]},
            json={"case_id": first["case_id"], "client_message_id": message_id, "body": "Где мои работы?"},
        )
        self.assertFalse(again.json()["created"])
        self.assertEqual(again.json()["message_id"], saved.json()["message_id"])
        stolen = client.get(
            "/api/support/v2/history",
            headers={"Authorization": "Guest " + second["session_id"] + "." + second["secret"]},
            params={"case_id": first["case_id"]},
        )
        self.assertEqual(stolen.status_code, 403)
        guessed = client.get(
            "/api/support/v2/history",
            headers={"Authorization": "Guest user_abcd.secret"},
        )
        self.assertEqual(guessed.status_code, 403)
        own = client.get(
            "/api/support/v2/history",
            headers={"Authorization": "Guest " + first["session_id"] + "." + first["secret"]},
            params={"case_id": first["case_id"]},
        )
        self.assertEqual(own.json()["messages"][0]["body"], "Где мои работы?")
        closed = client.post(
            "/api/support/v2/close",
            headers={"Authorization": "Guest " + first["session_id"] + "." + first["secret"]},
            json={"case_id": first["case_id"]},
        )
        self.assertEqual(closed.json()["status"], "closed")
        still = client.get(
            "/api/support/v2/history",
            headers={"Authorization": "Guest " + first["session_id"] + "." + first["secret"]},
            params={"case_id": first["case_id"]},
        )
        self.assertEqual(len(still.json()["messages"]), 1)
        targets = [row["target"] for row in support_archive.memory_store().outbox]
        self.assertNotIn("telegram", targets)

    def test_account_archive_stays_private(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        async def owner(auth, *, socket=False):
            return {"Bearer alice": "acc_alice", "Bearer bob": "acc_bob"}.get(auth, "")
        support_http._account_owner = owner
        alice = client.post("/api/support/v2/account-case", headers={"Authorization": "Bearer alice"}).json()
        again = client.post("/api/support/v2/account-case", headers={"Authorization": "Bearer alice"}).json()
        self.assertEqual(alice["case_id"], again["case_id"])
        self.assertFalse(again["created"])
        bob = client.post("/api/support/v2/account-case", headers={"Authorization": "Bearer bob"}).json()
        message_id = str(uuid.uuid4())
        saved = client.post(
            "/api/support/v2/messages",
            headers={"Authorization": "Bearer alice"},
            json={"case_id": alice["case_id"], "client_message_id": message_id, "body": "только Алисе"},
        )
        self.assertEqual(saved.status_code, 200)
        stolen = client.get(
            "/api/support/v2/history",
            headers={"Authorization": "Bearer bob"},
            params={"case_id": alice["case_id"]},
        )
        self.assertEqual(stolen.status_code, 403)
        stranger = client.post("/api/support/v2/account-case")
        self.assertEqual(stranger.status_code, 403)

    def test_attachment_is_private_and_typed(self):
        import base64
        import tempfile
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        opened = client.post("/api/support/v2/guest-session").json()
        headers = {"Authorization": "Guest " + opened["session_id"] + "." + opened["secret"]}
        png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
        missing = client.post(
            "/api/support/v2/messages",
            headers=headers,
            json={"case_id": opened["case_id"], "client_message_id": str(uuid.uuid4()), "attachment": "data:image/png;base64," + png},
        )
        self.assertEqual(missing.status_code, 503)
        with tempfile.TemporaryDirectory() as folder:
            os.environ["SUPPORT_ATTACHMENT_DIR"] = folder
            bad = client.post(
                "/api/support/v2/messages",
                headers=headers,
                json={"case_id": opened["case_id"], "client_message_id": str(uuid.uuid4()), "attachment": "data:text/html;base64,PGh0bWw+"},
            )
            self.assertEqual(bad.status_code, 400)
            saved = client.post(
                "/api/support/v2/messages",
                headers=headers,
                json={"case_id": opened["case_id"], "client_message_id": str(uuid.uuid4()), "body": "кадр", "attachment": "data:image/png;base64," + png},
            )
            self.assertEqual(saved.status_code, 200)
            key = client.get("/api/support/v2/history", headers=headers, params={"case_id": opened["case_id"]}).json()["messages"][0]["attachment_key"]
            other = client.post("/api/support/v2/guest-session").json()
            denied = client.get(
                "/api/support/v2/attachments/" + key,
                headers={"Authorization": "Guest " + other["session_id"] + "." + other["secret"]},
            )
            self.assertEqual(denied.status_code, 403)
            own = client.get("/api/support/v2/attachments/" + key, headers=headers)
            self.assertEqual(own.status_code, 200)
            self.assertEqual(own.headers["content-type"], "image/png")
            self.assertEqual(client.get("/api/support/v2/attachments/../" + key, headers=headers).status_code, 404)
            voice_id = str(uuid.uuid4())
            voice = client.post(
                "/api/support/v2/messages",
                headers=headers,
                json={"case_id": opened["case_id"], "client_message_id": voice_id, "attachment": "data:audio/webm;base64," + png},
            )
            self.assertEqual(voice.status_code, 200)
            operator_id = str(uuid.uuid4())
            operator = client.post(
                "/api/support/v2/messages",
                headers=headers,
                json={"case_id": opened["case_id"], "client_message_id": operator_id, "role": "operator", "channel": "live", "body": "Ответ оператора"},
            )
            self.assertEqual(operator.status_code, 200)
            history = client.get("/api/support/v2/history", headers=headers, params={"case_id": opened["case_id"]}).json()["messages"]
            by_id = {item["client_message_id"]: item for item in history}
            self.assertTrue(by_id[voice_id]["attachment_key"])
            heard = client.get("/api/support/v2/attachments/" + by_id[voice_id]["attachment_key"], headers=headers)
            self.assertEqual(heard.status_code, 200)
            self.assertEqual(heard.headers["content-type"], "audio/webm")
            self.assertEqual(by_id[operator_id]["role"], "operator")
            self.assertEqual(by_id[operator_id]["body"], "Ответ оператора")
            targets = [row["target"] for row in support_archive.memory_store().outbox]
            self.assertNotIn("telegram", targets)

    def test_outbox_does_not_send_until_deliver_is_on(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        opened = client.post("/api/support/v2/guest-session").json()
        headers = {"Authorization": "Guest " + opened["session_id"] + "." + opened["secret"]}
        calls = []

        def sender(message):
            calls.append(message["body"])
            return "tg-1"

        client.post(
            "/api/support/v2/messages",
            headers=headers,
            json={"case_id": opened["case_id"], "client_message_id": str(uuid.uuid4()), "body": "живому оператору", "channel": "live"},
        )
        queued = [row for row in support_archive.memory_store().outbox if row["target"] == "telegram"]
        self.assertEqual(queued[0]["status"], "queued")
        self.assertEqual(calls, [])
        support_archive.telegram_sender = sender
        os.environ["SUPPORT_ARCHIVE_V2_DELIVER"] = "1"
        client.post(
            "/api/support/v2/messages",
            headers=headers,
            json={"case_id": opened["case_id"], "client_message_id": str(uuid.uuid4()), "body": "второе", "channel": "live"},
        )
        self.assertEqual(calls, ["живому оператору", "второе"])
        support_archive.deliver_telegram(support_archive.memory_store(), sender)
        self.assertEqual(calls, ["живому оператору", "второе"])

        def fail(message):
            raise RuntimeError("down")

        support_archive.telegram_sender = fail
        client.post(
            "/api/support/v2/messages",
            headers=headers,
            json={"case_id": opened["case_id"], "client_message_id": str(uuid.uuid4()), "body": "сбой", "channel": "live"},
        )
        failed = next(row for row in support_archive.memory_store().outbox if row["status"] == "failed")
        attempts = failed["attempt_count"]
        support_archive.deliver_telegram(support_archive.memory_store(), lambda message: "рано")
        self.assertEqual(failed["attempt_count"], attempts)
        failed["next_attempt_at"] = "2000-01-01T00:00:00+00:00"
        support_archive.deliver_telegram(support_archive.memory_store(), lambda message: "tg-2")
        self.assertEqual(failed["status"], "delivered")
        self.assertEqual(failed["external_id"], "tg-2")

    def test_socket_uses_postgres_stand_in_without_telegram(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        os.environ["SUPPORT_ARCHIVE_V2_MEMORY"] = "0"
        conn = support_archive.IsolatedSqlConn()
        pool = support_archive.IsolatedPool(conn)

        async def pool_fn():
            return pool

        support_http._pg_pool = pool_fn
        async def owner(auth, *, socket=False):
            return "acc_one" if auth == "Bearer one" else ""
        support_http._account_owner = owner
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        guest = client.post("/api/support/v2/guest-session").json()
        with client.websocket_connect("/support/v2/ws") as socket:
            socket.send_json({"session_id": guest["session_id"], "secret": guest["secret"]})
            ready = socket.receive_json()
            self.assertTrue(ready["ok"])
            socket.send_json({"client_message_id": str(uuid.uuid4()), "body": "из сокета"})
            ack = socket.receive_json()
            self.assertEqual(ack["type"], "ack")
            self.assertTrue(ack["created"])
        self.assertEqual(conn.messages[0]["body"], "из сокета")
        self.assertFalse(any(row["target"] == "telegram" for row in conn.outbox))
        account = client.post("/api/support/v2/account-case", headers={"Authorization": "Bearer one"}).json()
        saved = client.post(
            "/api/support/v2/messages",
            headers={"Authorization": "Bearer one"},
            json={"case_id": account["case_id"], "client_message_id": str(uuid.uuid4()), "body": "аккаунт", "channel": "live"},
        )
        self.assertEqual(saved.status_code, 200)
        denied = client.get("/api/support/v2/history", headers={"Authorization": "Bearer other"}, params={"case_id": account["case_id"]})
        self.assertEqual(denied.status_code, 403)
        with client.websocket_connect("/support/v2/ws") as socket:
            socket.send_json({"session_id": guest["session_id"], "secret": guest["secret"], "cursor": 0})
            self.assertEqual(socket.receive_json()["type"], "ready")
            replay = socket.receive_json()
            self.assertEqual(replay["type"], "replay")
            self.assertEqual(replay["messages"][0]["body"], "из сокета")
            socket.send_json({"type": "delivered", "cursor": replay["messages"][0]["id"]})
            self.assertTrue(socket.receive_json()["ok"])
        self.assertEqual(next(row for row in conn.outbox if row["target"] == "client")["status"], "delivered")
        calls = []
        support_archive.telegram_sender = lambda message: calls.append(message["body"]) or "ext"
        os.environ["SUPPORT_ARCHIVE_V2_DELIVER"] = "1"
        import asyncio
        asyncio.run(support_archive.pg_deliver_telegram(conn, support_archive.telegram_sender))
        self.assertEqual(calls, ["аккаунт"])
        asyncio.run(support_archive.pg_deliver_telegram(conn, support_archive.telegram_sender))
        self.assertEqual(calls, ["аккаунт"])

    def test_archive_flag_off_keeps_route_closed(self):
        os.environ["SUPPORT_ARCHIVE_V2_ENABLED"] = "0"
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(support_http.router)
        client = TestClient(app)
        self.assertEqual(client.post("/api/support/v2/guest-session").status_code, 404)


class GuardTest(unittest.TestCase):
    def test_old_chat_ack_order_unchanged(self):
        text = open("main.py", encoding="utf-8").read()
        ack = text.find('SYSTEM_ACK:')
        save = text.find('await _support_save(client_id, "user", data)')
        self.assertGreater(ack, 0)
        self.assertLess(ack, save)
        self.assertIn("support_extra_router", text)
        self.assertNotIn("support_case_v2", text)

    def test_block_keeps_live_chat_and_hooks(self):
        block = open("pages/04-podderzhka.html", encoding="utf-8").read()
        self.assertIn("nyhelpKbIntercept", block)
        self.assertIn("CLIENT_CLOSED_DIALOG", block)
        self.assertIn("SYSTEM_ACK:", block)
        self.assertIn('class="kbopen"', block)
        self.assertIn('data-api="https://neiroyaga-backend-production.up.railway.app"', block)
        self.assertIn("nyhelpArchiveAck", block)
        self.assertIn("nyhelpArchiveClose", block)
        self.assertIn("nyhelpArchiveIncoming", block)
        self.assertIn("nyhelpArchiveSync", block)
        self.assertIn("nyhelpRestoreMessages", block)
        self.assertIn("!m.archiveId&&m.text===text", block)
        archive = open("support_pack/archive-client.js", encoding="utf-8").read()
        self.assertNotIn("channel", archive)
        self.assertNotIn("innerHTML", archive)
        self.assertIn("nyhelpRestoreMessages", archive)
        self.assertIn("/api/support/v2/attachments/", archive)
        self.assertIn("/api/support/v2/account-case", archive)
        self.assertIn("/api/support/v2/guest-session", archive)
        self.assertIn("nyt_token", archive)
        self.assertIn("Bearer ", archive)
        self.assertIn("account-case", block)
        self.assertIn("guest-session", block)
        script = open("support_pack/kb-client.js", encoding="utf-8").read()
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("new WebSocket", script)

    def test_v2_block_uses_account_socket(self):
        with open("pages/05-centr-podderzhki.html", encoding="utf-8") as handle:
            block = handle.read()
        self.assertIn('id="nyhelp-v2"', block)
        self.assertIn("/api/support/operator-identity", block)
        self.assertIn("SYSTEM_OP_AUTH:", block)
        self.assertIn("SYSTEM_OP_READY:1", block)
        self.assertIn("SYSTEM_OP_HELLO:1", block)
        self.assertIn("SYSTEM_OP_MESSAGE:", block)
        self.assertIn("SYSTEM_OP_TYPING:1", block)
        self.assertIn("SYSTEM_OP_READ:", block)
        self.assertIn("SYSTEM_OP_RATE:", block)
        self.assertIn("ny-op-rating", block)
        self.assertIn("?op=1", block)
        self.assertIn("&auth=frame", block)
        self.assertNotIn("new WebSocket(WS+cid)}", block)
        self.assertNotIn("гостевом режиме", block)
        self.assertNotIn("guestBoot(); return", block)
        self.assertIn("nyhelpLiveIdentityReady", block)
        self.assertIn("user_'+Math.random()", block)
        self.assertIn("nyhelpRestoreMessages", block)
        self.assertIn("/api/support/kb/categories", block)


if __name__ == "__main__":
    unittest.main()
