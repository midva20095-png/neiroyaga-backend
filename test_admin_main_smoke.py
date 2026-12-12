"""Import actual production app using dummy keys, without startup or external calls."""
import os
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient


class MainSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fresh CI environment only. Never load a real .env or make outbound requests.
        with patch.dict(os.environ, {"GEMINI_API_KEY":"ci-placeholder", "APP_SECRET":"ci-placeholder", "SUPPORT_KB_ENABLED":"0","SUPPORT_ARCHIVE_V2_ENABLED":"0"},clear=True):
            with patch("dotenv.load_dotenv",return_value=False):
                import main
        cls.main=main
        cls.client=TestClient(main.app)

    def test_admin_registration(self):
        self.assertIsNotNone(self.main._admin_security)
        self.assertIsNotNone(self.main._admin_alerts)
        for p in ("/admin","/admin/app/","/admin/manifest.webmanifest","/admin/sw.js","/admin/icon/192.png"):
            self.assertEqual(self.client.get(p).status_code,200,p)

    def test_real_admin_routes_default_deny(self):
        for route in self.main.app.routes:
            path=getattr(route,"path","")
            if not path.startswith("/api/admin/") or path in {"/api/admin/code","/api/admin/login","/api/admin/staff/login","/api/admin/import-users"}:
                continue
            path=path.replace("{email}","ci@example.test").replace("{case_id}","00000000-0000-0000-0000-000000000001")
            for method in getattr(route,"methods",set()) & {"GET","POST","PUT","PATCH","DELETE"}:
                self.assertEqual(self.client.request(method,path).status_code,401,(method,path))

    def test_public_health_unchanged(self):
        self.assertEqual(self.client.get("/health").status_code,200)

    def test_admin_page_not_cached(self):
        self.assertEqual(self.client.get("/admin").headers.get("cache-control"),"no-store")
