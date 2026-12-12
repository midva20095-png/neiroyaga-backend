import asyncio
import base64
import io
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from PIL import Image
from requests import Response

from admin_alerts import AdminAlerts, MANIFEST, WORKER, decode_key, install, make_identity, send_push, validate_subscription, valid_endpoint


def sample_subscription():
    _, public = make_identity()
    secret = base64.urlsafe_b64encode(b"x" * 16).decode().rstrip("=")
    return {"endpoint": "https://fcm.googleapis.com/fcm/send/test-device", "keys": {"p256dh": public, "auth": secret}}


class AdminPwaTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        async def page():
            return HTMLResponse("<h1>Admin</h1>")
        def auth(request: Request):
            return request.headers.get("x-admin-token") == "test-token"
        install(app, auth, lambda: None, page)
        self.client = TestClient(app)

    def test_manifest_worker_icons(self):
        m = self.client.get("/admin/manifest.webmanifest")
        self.assertEqual(m.status_code, 200)
        self.assertEqual(m.json()["scope"], "/admin/")
        self.assertEqual(m.json()["start_url"], "/admin/app/")
        self.assertEqual(self.client.get("/admin/app/").status_code, 200)
        sw = self.client.get("/admin/sw.js")
        self.assertEqual(sw.headers["service-worker-allowed"], "/admin/")
        self.assertIn("notificationclick", sw.text)
        self.assertNotIn("caches.open", sw.text)
        for size in (180, 192, 512):
            r = self.client.get(f"/admin/icon/{size}.png")
            self.assertEqual(Image.open(io.BytesIO(r.content)).size, (size, size))
        self.assertEqual(self.client.get("/admin/icon/100000.png").status_code, 404)

    def test_all_admin_api_routes_require_auth(self):
        for p in ("alerts", "push/key", "push/devices"):
            self.assertEqual(self.client.get("/api/admin/" + p).status_code, 401)
        for p in ("alerts/read", "push/subscribe", "push/unsubscribe", "push/revoke", "push/test"):
            self.assertEqual(self.client.post("/api/admin/" + p, json={}).status_code, 401)

    def test_db_failure_explicit_not_empty_success(self):
        r = self.client.get("/api/admin/alerts?summary=1", headers={"x-admin-token":"test-token"})
        self.assertEqual(r.status_code, 503)

    def test_endpoint_validation(self):
        for url in ("https://fcm.googleapis.com/a", "https://updates.push.services.mozilla.com/wpush/v2/a", "https://web.push.apple.com/a", "https://wns2-test.notify.windows.com/w/a"):
            self.assertTrue(valid_endpoint(url))
        for url in ("http://fcm.googleapis.com/a", "https://localhost/a", "https://169.254.169.254/a", "https://fcm.googleapis.com.evil.com/a", "https://evil@fcm.googleapis.com/a", "https://fcm.googleapis.com:8080/a", "https://fcm.googleapis.com/"):
            self.assertFalse(valid_endpoint(url))

    def test_valid_subscription_and_vapid_key(self):
        private, public = make_identity()
        self.assertTrue(private)
        self.assertEqual(len(decode_key(public)), 65)
        ident, endpoint, p256dh, auth = validate_subscription(sample_subscription())
        self.assertEqual(len(ident), 64)
        self.assertEqual(len(decode_key(auth)), 16)
        bad = sample_subscription()
        bad["keys"]["auth"] = "bad"
        with self.assertRaises(ValueError):
            validate_subscription(bad)

    def test_webpush_encryption_and_redirect_policy_without_network(self):
        private, _ = make_identity()
        ident, endpoint, p256dh, auth = validate_subscription(sample_subscription())
        device = {"id": ident, "endpoint": endpoint, "p256dh": p256dh, "auth": auth}
        response = Response()
        response.status_code = 201
        response._content = b""
        with patch("requests.Session.request", return_value=response) as request:
            self.assertEqual(send_push(device, private, True), "sent")
            self.assertFalse(request.call_args.kwargs["allow_redirects"])
            self.assertEqual(request.call_args.args[1], endpoint)
            self.assertNotEqual(request.call_args.kwargs["data"], b'{"test": true}')
        response.status_code = 410
        with patch("requests.Session.request", return_value=response):
            self.assertEqual(send_push(device, private), "expired")

    def test_only_metadata_is_queued(self):
        async def run():
            alerts = AdminAlerts(lambda: None)
            # Suppress the consumer so the actual queued item can be inspected.
            alerts.task = asyncio.current_task()
            alerts.enqueue("user_example", "private customer message")
            self.assertEqual(alerts.queue.get_nowait(), ("user_example", "text"))
            alerts.enqueue("user_example", "data:image/jpeg;base64,example")
            self.assertEqual(alerts.queue.get_nowait(), ("user_example", "photo"))
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
