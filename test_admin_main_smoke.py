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

    def test_existing_live_bridge_and_enhanced_delivery(self):
        import asyncio
        import json
        from unittest.mock import AsyncMock
        m=self.main
        async def run():
            legacy=AsyncMock()
            enhanced=AsyncMock()
            connections={"user_legacy1":{"ws":legacy},"user_enhanced1":{"ws":enhanced,"operator_v1":True}}
            with patch.object(m,"support_conns",connections),patch.object(m,"db_ready",return_value=False):
                self.assertTrue(await m._support_deliver("user_legacy1","Text",123))
                legacy.send_text.assert_awaited_once_with("Text")
                self.assertTrue(await m._support_deliver("user_enhanced1","Text",124))
                frame=enhanced.send_text.await_args.args[0]
                self.assertTrue(frame.startswith("SYSTEM_OP_MESSAGE:"))
                data=json.loads(frame.split(":",1)[1])
                self.assertEqual(data["body"],"Text")
                self.assertEqual(data["id"],124)
                self.assertEqual(connections["user_enhanced1"]["operator_receipts"][124][0],data["nonce"])
                enhanced.send_text.reset_mock()
                self.assertTrue(await m._support_deliver("user_enhanced1","Telegram text"))
                enhanced.send_text.assert_awaited_once_with("Telegram text")
        asyncio.run(run())

    def test_site_support_identity_and_socket(self):
        from starlette.websockets import WebSocketDisconnect
        m=self.main
        email="ci@example.test"
        token=m.make_token(email)
        path="/api/support/operator-identity"
        self.assertEqual(self.client.get(path).status_code,401)
        self.assertEqual(self.client.get(path,headers={"Authorization":"Bearer bogus"}).status_code,401)
        result=self.client.get(path,headers={"Authorization":"Bearer "+token})
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.headers["cache-control"],"no-store")
        cid=result.json()["client_id"]
        self.assertEqual(cid,m.support_site_acc_id(email))
        self.assertNotEqual(cid,m.support_acc_id(email))
        self.assertEqual(m._admin_operator.verified(cid,email),email)
        self.assertIsNone(m._admin_operator.verified(cid,"other@example.test"))
        with patch.object(m,"db_ready",return_value=False):
            with self.client.websocket_connect("/support/ws/"+cid+"?op=1&auth=frame") as ws:
                ws.send_text("SYSTEM_OP_AUTH:"+token)
                self.assertEqual(ws.receive_text(),"SYSTEM_CONNECTED")
                self.assertEqual(ws.receive_text(),"SYSTEM_OP_READY:1")
            with self.client.websocket_connect("/support/ws/"+cid+"?op=1&auth=frame") as ws:
                ws.send_text("SYSTEM_OP_AUTH:"+m.make_token("other@example.test"))
                with self.assertRaises(WebSocketDisconnect) as exc:
                    ws.receive_text()
                self.assertEqual(exc.exception.code,1008)
            with self.client.websocket_connect("/support/ws/user_test1?op=1") as ws:
                self.assertEqual(ws.receive_text(),"SYSTEM_CONNECTED")
                self.assertEqual(ws.receive_text(),"SYSTEM_OP_READY:1")
