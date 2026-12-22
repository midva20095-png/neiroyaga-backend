import os
import unittest

os.environ["GEMINI_API_KEY"] = "isolated-not-used"

from fastapi.testclient import TestClient

from main import app


class SitePagesTest(unittest.TestCase):
    def test_chat_page_is_served_without_cache(self):
        client = TestClient(app)
        response = client.get("/chat")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertIn("Manrope", response.text)
        self.assertIn("Unbounded", response.text)
        self.assertIn("--nya-text-font", response.text)
        self.assertIn("--nya-headline-font", response.text)
        self.assertNotIn("--t-text-font", response.text)
        self.assertNotIn(".t-records", response.text)
        self.assertNotIn("transfer-to-bot", response.text)
        self.assertNotIn("Перенос в Telegram", response.text)
        self.assertNotIn("data-act=\"tobot\"", response.text)

    def test_missing_page_returns_json_404(self):
        client = TestClient(app)
        response = client.get("/chat-missing")
        self.assertEqual(response.status_code, 404)

    def test_support_pages_are_served_without_cache(self):
        client = TestClient(app)
        for path in ("/podderzhka", "/centr-podderzhki"):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers.get("cache-control"), "no-store")
            self.assertIn("nyhelp", response.text)
            self.assertNotIn("tab=move", response.text)
            self.assertNotIn("Как перенести кредиты", response.text)

    def test_site_transfer_create_api_is_gone(self):
        client = TestClient(app)
        for method in ("get", "post", "put", "patch", "delete"):
            response = getattr(client, method)("/api/cabinet/transfer-to-bot")
            self.assertEqual(response.status_code, 410, method)
            body = response.json()
            self.assertEqual(body.get("ok"), False)
        pull = client.post("/api/telegram/pull", json={})
        self.assertNotEqual(pull.status_code, 410)
        refund = client.post("/api/telegram/pull/refund", json={})
        self.assertNotEqual(refund.status_code, 410)
        transfer = client.post("/api/telegram/transfer", json={})
        self.assertNotEqual(transfer.status_code, 410)
        balance = client.post("/api/telegram/balance", json={})
        self.assertNotEqual(balance.status_code, 410)

    def test_old_feed_is_gone(self):
        client = TestClient(app)
        response = client.get("/lenta", follow_redirects=False)
        self.assertEqual(response.status_code, 410)
        self.assertNotIn("location", response.headers)

    def test_old_game_hall_is_gone(self):
        client = TestClient(app)
        response = client.get("/glavnaymenuigr", follow_redirects=False)
        self.assertEqual(response.status_code, 410)
        self.assertNotIn("location", response.headers)

    def test_removed_social_routes_are_gone(self):
        client = TestClient(app)
        for path in ("/api/forum", "/api/hall", "/api/dm/inbox/a@b.c", "/api/heroes/cat.jpg"):
            response = client.get(path)
            self.assertEqual(response.status_code, 404, path)


if __name__ == "__main__":
    unittest.main()
