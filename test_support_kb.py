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


def publish():
    os.environ["SUPPORT_KB_ENABLED"] = "1"
    os.environ["SUPPORT_KB_PUBLISH_REVISION"] = support_kb.source()["revision"]


class KnowledgeTest(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("SUPPORT_KB_ENABLED", None)
        os.environ.pop("SUPPORT_KB_PUBLISH_REVISION", None)

    def test_pack_shape(self):
        info = support_kb.validate()
        self.assertEqual(info["articles"], 43)
        self.assertEqual(info["categories"], 9)
        self.assertEqual(info["status"], "draft_review_required")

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
        block = open("tilda/04-podderzhka.html", encoding="utf-8").read()
        self.assertIn("nyhelpKbIntercept", block)
        self.assertIn("CLIENT_CLOSED_DIALOG", block)
        self.assertIn("SYSTEM_ACK:", block)
        self.assertIn('class="kbopen"', block)
        self.assertIn('data-api="https://neiroyaga-backend-production.up.railway.app"', block)
        script = open("support_pack/kb-client.js", encoding="utf-8").read()
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("new WebSocket", script)


if __name__ == "__main__":
    unittest.main()
