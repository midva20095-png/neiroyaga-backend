import base64
import hashlib
import hmac
import unittest
import site_ws_auth


def signed(email, expiry, secret="fixture-secret"):
    payload = f"{email}|{expiry}"
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{signature}".encode()).decode()


class WebsiteSocketAuthTests(unittest.TestCase):
    def test_allowed_origins(self):
        for origin in site_ws_auth.ORIGINS:
            self.assertTrue(site_ws_auth.allowed_origin(origin))
        for origin in (None, "", "null", "https://babayagaland.ru.example.invalid", "http://babayagaland.ru"):
            self.assertFalse(site_ws_auth.allowed_origin(origin))

    def test_frame_authenticates_only_signed_unexpired_subject(self):
        prefix = site_ws_auth.PREFIX
        valid = signed("Fixture@Example.invalid", 200)
        self.assertEqual(site_ws_auth.frame_subject(prefix + valid, "fixture-secret", 100), "fixture@example.invalid")
        self.assertEqual(site_ws_auth.frame_subject(prefix + valid, "different-secret", 100), "")
        self.assertEqual(site_ws_auth.frame_subject(prefix + valid, "fixture-secret", 200), "")

    def test_malformed_or_non_auth_frame_rejected(self):
        prefix = site_ws_auth.PREFIX
        for frame in (None, b"binary", "", "hello", '{"prompt":"test"}', prefix, prefix + "a" * 4096, prefix + "not a token", prefix + signed("fixture@example.invalid", 200) + "\n"):
            self.assertEqual(site_ws_auth.frame_subject(frame, "fixture-secret", 100), "")


# Execute the actual endpoint's handshake from the source AST, without importing
# main.py, starting services, connecting to DB or running a generation.
import ast
import asyncio
from pathlib import Path


class FakeDisconnect(Exception):
    pass


class FakeSocket:
    def __init__(self, query, origin, frame=None, failure=None):
        self.query_params = query
        self.headers = {"origin": origin}
        self.frame = frame
        self.failure = failure
        self.accepted = 0
        self.closed = None
        self.received = 0
        self.messages = []

    async def accept(self):
        self.accepted += 1

    async def receive_text(self):
        self.received += 1
        if self.failure:
            raise self.failure
        return self.frame

    async def close(self, code):
        self.closed = code


class ActualEndpointHandshakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "websocket_endpoint")
        # Stop immediately before the actual generation loop.
        stop = next(i for i, n in enumerate(fn.body) if isinstance(n, ast.Try) and any(isinstance(x, ast.While) for x in n.body))
        fn.decorator_list = []
        fn.body = fn.body[:stop]
        self.charges = []
        self.legacy_calls = []

        async def credits(email, cost):
            self.charges.append((email, cost))
            return {"credits": 12}

        async def send(ws, data):
            ws.messages.append(data)

        def legacy(email, token):
            self.legacy_calls.append((email, token))
            return token == "legacy-fixture"

        env = {"WebSocket": FakeSocket, "asyncio": asyncio, "site_ws_auth": site_ws_auth,
               "APP_SECRET": "fixture-secret", "WebSocketDisconnect": FakeDisconnect,
               "check_and_deduct_credits": credits, "safe_send": send,
               "is_authorized": legacy, "print": lambda *a: None}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), "actual_handshake", "exec"), env)
        self.handshake = env["websocket_endpoint"]

    async def test_valid_frame_ready_and_zero_credit_check(self):
        ws = FakeSocket({"auth": "frame"}, "https://babayagaland.ru",
                        site_ws_auth.PREFIX + signed("fixture@example.invalid", 4102444800))
        await self.handshake(ws, "session")
        self.assertEqual(ws.accepted, 1)
        self.assertEqual(ws.received, 1)
        self.assertEqual(self.charges, [("fixture@example.invalid", 0)])
        self.assertEqual(self.legacy_calls, [])
        self.assertIs(ws.messages[0]["auth"], True)
        self.assertEqual(ws.messages[0]["credits"], 12)

    async def test_wrong_origin_path_or_query_never_accepts(self):
        for path, query, origin in [
            ("session", {"auth": "frame"}, "https://evil.invalid"),
            ("fixture@example.invalid", {"auth": "frame"}, "https://babayagaland.ru"),
            ("session", {"auth": "frame", "token": "bad"}, "https://babayagaland.ru"),
        ]:
            ws = FakeSocket(query, origin)
            await self.handshake(ws, path)
            self.assertEqual((ws.accepted, ws.received, ws.closed), (0, 0, 1008))
        self.assertEqual(self.charges, [])

    async def test_invalid_expired_or_non_auth_frame_never_reaches_credits(self):
        for frame in ('{"prompt":"must not run"}', site_ws_auth.PREFIX + "bad",
                      site_ws_auth.PREFIX + signed("fixture@example.invalid", 1)):
            ws = FakeSocket({"auth": "frame"}, "https://babayagaland.ru", frame)
            await self.handshake(ws, "session")
            self.assertEqual(ws.closed, 4401)
            self.assertIs(ws.messages[0]["auth"], False)
        self.assertEqual(self.charges, [])

    async def test_timeout_and_disconnect_never_reach_credits(self):
        for error in (asyncio.TimeoutError(), FakeDisconnect(), KeyError("text")):
            ws = FakeSocket({"auth": "frame"}, "https://babayagaland.ru", failure=error)
            await self.handshake(ws, "session")
            if not isinstance(error, FakeDisconnect):
                self.assertEqual(ws.closed, 4401)
        self.assertEqual(self.charges, [])

    async def test_legacy_handshake_unchanged(self):
        ws = FakeSocket({"token": "legacy-fixture"}, None)
        await self.handshake(ws, "fixture@example.invalid")
        self.assertEqual(self.legacy_calls, [("fixture@example.invalid", "legacy-fixture")])
        self.assertEqual(ws.received, 0)
        self.assertNotIn("auth", ws.messages[0])
        self.assertEqual(self.charges, [("fixture@example.invalid", 0)])


if __name__ == "__main__":
    unittest.main()
