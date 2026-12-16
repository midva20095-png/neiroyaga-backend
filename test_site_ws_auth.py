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

        async def legacy(email, token, *, socket=False):
            self.legacy_calls.append((email, token))
            return token == "legacy-fixture"

        async def subject(token, *, socket=False):
            return site_ws_auth.site_session.subject(token, "fixture-secret")

        class SessionUnavailable(Exception):
            pass
        env = {"SESSION_REVOCATION_ENABLED": False, "WebSocket": FakeSocket, "asyncio": asyncio, "site_ws_auth": site_ws_auth,
               "APP_SECRET": "fixture-secret", "WebSocketDisconnect": FakeDisconnect,
               "check_and_deduct_credits": credits, "safe_send": send,
               "is_authorized": legacy, "token_subject": subject, "print": lambda *a: None,
               "SessionUnavailable": SessionUnavailable, "SESSION_DOWN": "down",
               "bind_socket": lambda websocket, claims: True, "site_session": site_ws_auth.site_session}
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

    async def test_legacy_query_token_is_refused(self):
        ws = FakeSocket({"token": "legacy-fixture"}, None)
        await self.handshake(ws, "fixture@example.invalid")
        self.assertEqual(ws.closed, 1008)
        self.assertEqual(ws.accepted, 0)
        self.assertEqual(self.legacy_calls, [])
        self.assertEqual(self.charges, [])



class CabinetSocketHandshakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import re
        tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "support_ws")
        # Execute actual handshake through SYSTEM_CONNECTED, before queue delivery.
        stop = next(i for i, n in enumerate(fn.body) if isinstance(n, ast.If) and ast.unparse(n.test) == "site_account and db_ready()")
        fn.decorator_list = []
        fn.body = fn.body[:stop]
        self.connections = {}
        self.email = "fixture@example.invalid"
        self.cabinet = "acc_" + "a" * 20
        self.site = "acc_s" + "b" * 20
        self.token = signed(self.email, 4102444800)
        async def subject(t, *, socket=False):
            return site_ws_auth.site_session.subject(t, "fixture-secret")
        async def authorized(email, token, *, socket=False):
            return await subject(token) == email
        class SessionUnavailable(Exception):
            pass
        env = {"SESSION_REVOCATION_ENABLED": False, "WebSocket": FakeSocket, "asyncio": asyncio, "hmac": hmac,
               "SUPPORT_ID_RE": re.compile(r"^(user|acc)_[a-z0-9]{4,24}$"),
               "site_ws_auth": site_ws_auth, "APP_SECRET": "fixture-secret",
               "WebSocketDisconnect": FakeDisconnect, "token_subject": subject,
               "norm_email": lambda e: str(e or "").strip().lower(),
               "is_authorized": authorized,
               "support_acc_id": lambda email: self.cabinet if email == self.email else "acc_" + "c"*20,
               "support_site_acc_id": lambda email: self.site if email == self.email else "acc_s" + "d"*20,
               "support_conns": self.connections, "db_ready": lambda: False,
               "SessionUnavailable": SessionUnavailable, "SESSION_DOWN": "down",
               "bind_socket": lambda websocket, claims: True, "site_session": site_ws_auth.site_session}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), "actual_support_handshake", "exec"), env)
        self.handshake = env["support_ws"]

    def socket(self, query, frame=None, origin="https://babayagaland.ru"):
        ws = FakeSocket(query, origin, frame)
        async def send_text(data):
            ws.messages.append(data)
        ws.send_text = send_text
        return ws

    async def test_cabinet_keeps_account_id_and_site_account_false(self):
        ws = self.socket({"auth": "cabinet-frame"}, site_ws_auth.CABINET_PREFIX + self.token)
        await self.handshake(ws, self.cabinet)
        self.assertEqual(ws.accepted, 1)
        self.assertEqual(ws.messages, ["SYSTEM_CONNECTED"])
        self.assertEqual(self.connections[self.cabinet]["email"], self.email)
        self.assertFalse(self.connections[self.cabinet]["site_account"])
        self.assertNotIn(self.site, self.connections)

    async def test_cabinet_rejects_wrong_id_origin_frame_and_query(self):
        cases = [
            (self.site, {"auth": "cabinet-frame"}, site_ws_auth.CABINET_PREFIX + self.token, "https://babayagaland.ru"),
            (self.cabinet, {"auth": "cabinet-frame"}, site_ws_auth.PREFIX + self.token, "https://babayagaland.ru"),
            (self.cabinet, {"auth": "cabinet-frame"}, site_ws_auth.CABINET_PREFIX + self.token, "https://evil.invalid"),
            (self.cabinet, {"auth": "cabinet-frame", "token": self.token}, site_ws_auth.CABINET_PREFIX + self.token, "https://babayagaland.ru"),
            ("user_test", {"auth": "cabinet-frame"}, site_ws_auth.CABINET_PREFIX + self.token, "https://babayagaland.ru"),
        ]
        for client_id, query, frame, origin in cases:
            ws = self.socket(query, frame, origin)
            await self.handshake(ws, client_id)
            self.assertEqual(ws.closed, 1008)
        self.assertEqual(self.connections, {})

    async def test_legacy_cabinet_and_separate_site_preserved(self):
        legacy = self.socket({"email": self.email, "token": self.token})
        await self.handshake(legacy, self.cabinet)
        self.assertEqual(legacy.accepted, 1)
        self.assertFalse(self.connections[self.cabinet]["site_account"])
        separate = self.socket({"auth": "frame"}, "SYSTEM_OP_AUTH:" + self.token)
        await self.handshake(separate, self.site)
        self.assertEqual(separate.accepted, 1)
        self.assertTrue(self.connections[self.site]["site_account"])
        self.assertIs(self.connections[self.cabinet]["ws"], legacy)


if __name__ == "__main__":
    unittest.main()
