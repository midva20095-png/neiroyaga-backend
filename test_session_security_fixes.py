"""Изолированные проверки трёх исправлений. Боевая база и платные модели не используются."""
import ast
import asyncio
import contextvars
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import site_session


def _load(names):
    tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
    selected = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []
            selected.append(node)
    missing = names - {node.name for node in selected}
    if missing:
        raise AssertionError(f"не найдены функции: {sorted(missing)}")
    return selected


class SessionDown(Exception):
    def __init__(self):
        self.status_code = 503
        super().__init__("down")


class GenerationCheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pool = SimpleNamespace(value=4, fail=False)

        async def fetchval(query, email):
            self.pool.queries = getattr(self.pool, "queries", []) + [(query, email)]
            self.pool.queries = self.pool.queries
            if self.pool.fail:
                raise ConnectionError("postgres down")
            return self.pool.value

        self.pool.fetchval = fetchval
        self.generation = contextvars.ContextVar("paid_generation", default=None)
        env = {
            "site_session": site_session,
            "APP_SECRET": "fixture-secret",
            "DATABASE_URL": "postgres://fixture",
            "db_ready": lambda: True,
            "db_pool": self.pool,
            "SESSION_REVOCATION_ENABLED": False,
            "_session_registry": None,
            "SessionUnavailable": SessionDown,
            "_paid_generation": self.generation,
        }
        selected = _load({"token_subject", "check_token"})
        exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), "generation", "exec"), env)
        self.subject = env["token_subject"]
        self.check = env["check_token"]
        self.email = "fixture@example.invalid"
        self.current = site_session.issue(self.email, "fixture-secret", 3600, generation=4)
        self.stale = site_session.issue(self.email, "fixture-secret", 3600, generation=3)
        self.other = site_session.issue("other@example.invalid", "fixture-secret", 3600, generation=4)

    async def test_generation_is_checked_with_revocation_off_and_on(self):
        for flag in (False, True):
            with self.subTest(flag=flag):
                env_flag = flag
                # The extracted function reads the global on each call.
                tree_globals = self.subject.__globals__
                tree_globals["SESSION_REVOCATION_ENABLED"] = env_flag
                if flag:
                    registry = SimpleNamespace(ready=True)

                    async def not_revoked(claims):
                        return False

                    registry.is_revoked_authoritative = not_revoked
                    tree_globals["_session_registry"] = registry
                self.assertEqual(await self.subject(self.current), self.email)
                self.assertEqual(await self.subject(self.stale), "")
                self.assertFalse(await self.check("other@example.invalid", self.current))
                self.assertTrue(await self.check(self.email, self.current))

    async def test_database_outage_is_unavailable_not_an_empty_session(self):
        self.pool.fail = True
        with self.assertRaises(SessionDown):
            await self.subject(self.current, socket=True)
        self.pool.fail = False
        self.subject.__globals__["db_ready"] = lambda: False
        with self.assertRaises(SessionDown):
            await self.subject(self.current)
        self.assertEqual(await self.subject("not-a-token"), "")

    async def test_without_database_legacy_token_still_passes(self):
        self.subject.__globals__["DATABASE_URL"] = ""
        legacy = site_session.issue(self.email, "fixture-secret", 3600, generation=0)
        self.assertEqual(await self.subject(legacy), self.email)


class _Conn:
    def __init__(self, row):
        self.row = dict(row)
        self.updates = []

    def transaction(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def acquire(self):
        return self

    async def fetchrow(self, query, email):
        self.query = query
        self.email = email
        return self.row

    async def fetchval(self, query, email, cost=None):
        if "UPDATE" in query:
            self.updates.append((email, cost))
            self.row["credits"] -= cost
            return self.row["credits"]
        return self.row["credits"]


class DeductRaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.conn = _Conn({"session_generation": 4, "credits": 100})
        self.generation = contextvars.ContextVar("paid_generation", default=None)
        env = {
            "norm_email": lambda email: str(email or "").strip().lower(),
            "db_pool": self.conn,
            "_paid_generation": self.generation,
        }

        async def db_log(con, email, amount, balance, kind, note, category):
            con.logged = (email, amount, balance, kind)

        env["db_log"] = db_log
        selected = _load({"db_deduct"})
        exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), "deduct", "exec"), env)
        self.deduct = env["db_deduct"]

    async def test_stale_generation_does_not_charge_and_locks_the_user_row(self):
        self.generation.set(3)
        result = await self.deduct("Fixture@Example.invalid", 10, "чат", "chat")
        self.assertTrue(result["revoked"])
        self.assertFalse(result["success"])
        self.assertEqual(result["credits"], 100)
        self.assertEqual(self.conn.updates, [])
        self.assertIn("FOR UPDATE", self.conn.query)
        self.assertEqual(self.conn.email, "fixture@example.invalid")

    async def test_current_generation_charges_once(self):
        self.generation.set(4)
        result = await self.deduct("fixture@example.invalid", 10, "чат", "chat")
        self.assertTrue(result["success"])
        self.assertEqual(result["credits"], 90)
        self.assertEqual(self.conn.updates, [("fixture@example.invalid", 10)])
        self.assertEqual(self.conn.logged[1], -10)


class _Socket:
    def __init__(self, email):
        self.claims = SimpleNamespace(email=email)
        self.closed = False
        self.busy = False
        self.drop_when_idle = False
        self.closes = 0

    async def close(self):
        self.closed = True
        self.closes += 1


class SocketRevokeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from site_socket_guard import SCOPE_KEY
        self.active = set()
        env = {
            "norm_email": lambda email: str(email or "").strip().lower(),
            "_active_session_sockets": self.active,
            "asyncio": asyncio,
            "SCOPE_KEY": SCOPE_KEY,
            "WebSocket": object,
        }
        selected = _load({"drop_user_sockets", "hold_socket", "release_socket"})
        exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), "sockets", "exec"), env)
        self.drop = env["drop_user_sockets"]
        self.hold = env["hold_socket"]
        self.release = env["release_socket"]
        self.key = SCOPE_KEY

    async def test_password_change_closes_tabs_but_not_another_user_or_a_paid_job(self):
        idle = _Socket("fixture@example.invalid")
        busy = _Socket("fixture@example.invalid")
        busy.busy = True
        other = _Socket("other@example.invalid")
        self.active.update({idle, busy, other})
        await self.drop("Fixture@Example.invalid")
        self.assertTrue(idle.closed)
        self.assertFalse(busy.closed)
        self.assertTrue(busy.drop_when_idle)
        self.assertFalse(other.closed)
        websocket = SimpleNamespace(scope={self.key: busy})
        self.release(websocket)
        await asyncio.sleep(0)
        self.assertTrue(busy.closed)
        self.assertFalse(other.closed)

    async def test_hold_marks_only_the_current_socket(self):
        busy = _Socket("fixture@example.invalid")
        other = _Socket("other@example.invalid")
        self.hold(SimpleNamespace(scope={self.key: busy}))
        self.assertTrue(busy.busy)
        self.assertFalse(other.busy)


class _Bytes:
    def __init__(self, payload):
        self.payload = payload
        self.closed = False

    def recv(self, size):
        part = self.payload[:size]
        self.payload = self.payload[size:]
        return part

    def close(self):
        self.closed = True


class FileStreamTests(unittest.TestCase):
    def setUp(self):
        selected = _load({"_file_recv", "_read_http_head", "_file_chunks"})
        env = {"time": time, "OSError": OSError, "TimeoutError": TimeoutError, "ValueError": ValueError}
        module = ast.Module(body=[], type_ignores=[])
        # Constants live as assignments, not functions. Copy the names the helpers read.
        source = Path(__file__).with_name("main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                target = node.targets[0]
                if isinstance(target, ast.Name) and target.id.startswith("FILE_"):
                    module.body.append(node)
        module.body.extend(selected)
        exec(compile(ast.fix_missing_locations(module), "file_stream", "exec"), env)
        self.head = env["_read_http_head"]
        self.chunks = env["_file_chunks"]
        self.limit = env["FILE_STREAM_CHUNK"]
        self.header_limit = env["FILE_HEADER_LIMIT"]

    def test_ordinary_and_large_bodies_stream_in_bounded_pieces(self):
        small = b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 5\r\n\r\nhello"
        sock = _Bytes(small)
        status, headers, rest = self.head(sock, time.monotonic() + 5)
        self.assertEqual(status, 200)
        self.assertEqual(rest, b"hello")
        pieces = list(self.chunks(_Bytes(b""), rest, headers, time.monotonic() + 5))
        self.assertEqual(b"".join(pieces), b"hello")

        size = 200_000
        body = b"B" * size
        frame = f"{size:x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
        stream = _Bytes(frame)
        pieces = list(self.chunks(stream, b"", {"transfer-encoding": "chunked"}, time.monotonic() + 30))
        self.assertEqual(b"".join(pieces), body)
        self.assertLessEqual(max(len(part) for part in pieces), self.limit)
        self.assertTrue(stream.closed)

    def test_corrupt_incomplete_and_slow_responses_close_the_socket(self):
        broken = _Bytes(b"zzzz\r\n")
        with self.assertRaises(OSError):
            list(self.chunks(broken, b"", {"transfer-encoding": "chunked"}, time.monotonic() + 5))
        self.assertTrue(broken.closed)

        short = _Bytes(b"")
        with self.assertRaises(OSError):
            list(self.chunks(short, b"", {"content-length": "10"}, time.monotonic() + 5))
        self.assertTrue(short.closed)

        slow = _Bytes(b"a" * 100)
        with self.assertRaises(TimeoutError):
            list(self.chunks(slow, b"", {"content-length": "100"}, time.monotonic() - 1))
        self.assertTrue(slow.closed)

        huge = _Bytes(b"H" * (self.header_limit + 100))
        with self.assertRaises(OSError):
            self.head(huge, time.monotonic() + 5)

    def test_client_disconnect_closes_the_socket(self):
        size = 100_000
        frame = f"{size:x}\r\n".encode() + (b"C" * size) + b"\r\n0\r\n\r\n"
        stream = _Bytes(frame)
        generator = self.chunks(stream, b"", {"transfer-encoding": "chunked"}, time.monotonic() + 30)
        self.assertTrue(next(generator))
        generator.close()
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
