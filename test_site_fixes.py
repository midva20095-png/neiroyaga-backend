import ast
import base64
import hashlib
import hmac
import ipaddress
import socket
import unittest
from pathlib import Path

import site_session


def _load(names):
    tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
    picked = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names]
    env = {
        "GIFT_NOMINALS": {500: 525, 1000: 1060, 2500: 2750},
        "VIP_PACK_RUB": 5000,
        "VIP_PACK_CREDITS": 5500,
        "PAYMENT_PACKAGES": {},
        "PUBLIC_PACKS": {250.0: 250, 500.0: 525, 1000.0: 1060, 2500.0: 2750},
        "FILE_HOSTS": ("bratuha.ru", "selstorage.ru", "aiquickdraw.com", "kie.ai", "redpandaai.co"),
        "ipaddress": ipaddress,
        "socket": socket,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=picked, type_ignores=[])), "site_fixes", "exec"), env)
    return env


class SessionGenerationTests(unittest.TestCase):
    def test_new_token_carries_generation_and_legacy_stays_zero(self):
        secret = "fixture-secret"
        fresh = site_session.issue("Fixture@Example.invalid", secret, 60, now=1_000, generation=4)
        got = site_session.claims(fresh, secret, now=1_000)
        self.assertEqual(got.email, "fixture@example.invalid")
        self.assertEqual(got.generation, 4)
        payload = "fixture@example.invalid|1060"
        sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        old = base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()
        self.assertEqual(site_session.claims(old, secret, now=1_000).generation, 0)


class CreditMapTests(unittest.TestCase):
    def setUp(self):
        self.credits = _load({"credits_for_paid"})["credits_for_paid"]

    def test_amount_not_browser_credits(self):
        self.assertEqual(self.credits(500, {"credits": 999999}), 525)
        self.assertIsNone(self.credits(1, {"credits": 999999}))
        self.assertEqual(self.credits(500, {"gift": "1", "credits": 1}), 525)
        self.assertEqual(self.credits(5000, {"vip": "1", "credits": 1}), 5500)
        self.assertIsNone(self.credits(5000, {"gift": "1"}))
        self.assertEqual(self.credits("250.00", None, packages={}), 250)
        self.assertEqual(self.credits(1000, {}, packages={1000.0: 1060}), 1060)


class FilePinTests(unittest.TestCase):
    def test_literal_and_foreign_hosts_are_refused(self):
        env = _load({"_FileDenied", "_file_host_ok", "_public_ip"})
        denied = env["_FileDenied"]
        self.assertTrue(env["_file_host_ok"]("cdn.selstorage.ru"))
        self.assertFalse(env["_file_host_ok"]("selstorage.ru.evil.invalid"))
        self.assertFalse(env["_file_host_ok"]("127.0.0.1"))
        for host in ("127.0.0.1", "169.254.169.254", "10.1.2.3", "::1"):
            with self.assertRaises(denied):
                env["_public_ip"](host, 443)


if __name__ == "__main__":
    unittest.main()
