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
        self.assertIn("--t-text-font", response.text)
        self.assertNotIn(".t-records", response.text)

    def test_missing_page_returns_json_404(self):
        client = TestClient(app)
        response = client.get("/chat-missing")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
