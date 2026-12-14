import unittest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from admin_privacy import install, INVENTORY
from admin_staff import permitted


class PrivacyInventoryTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        @app.middleware("http")
        async def fake_session(request: Request, call_next):
            request.state.admin_role = request.headers.get("x-test-role")
            return await call_next(request)
        install(app, lambda request: bool(request.state.admin_role))
        self.client = TestClient(app)

    def test_requires_owner(self):
        self.assertEqual(self.client.get("/api/admin/privacy").status_code,401)
        for role in ("support","moderator","finance"):
            self.assertEqual(self.client.get("/api/admin/privacy",headers={"x-test-role":role}).status_code,403)
            self.assertFalse(permitted(role,"GET","/api/admin/privacy"))

    def test_inventory_only(self):
        r = self.client.get("/api/admin/privacy",headers={"x-test-role":"owner","Cookie":"nyt_token=test-secret; ny_cookie_choice=v1-essential"})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        d = r.json()
        self.assertEqual(d["inventory_type"],"source_code")
        self.assertEqual(d["policy_version"],"v2-essential")
        self.assertFalse(d["server_acknowledgement_log"])
        self.assertEqual(d["retention_days"],180)
        self.assertIn("Сбросить выбор",d["user_controls"])
        self.assertFalse(d["analytics_enabled_by_cookie_module"])
        self.assertFalse(d["advertising_enabled_by_cookie_module"])
        self.assertEqual(d["items"],list(INVENTORY))
        self.assertNotIn("test-secret",r.text)
        self.assertEqual(len(d["items"]),len({x["name"] for x in d["items"]}))
        self.assertEqual(self.client.post("/api/admin/privacy",json={}).status_code,405)
