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


if __name__ == "__main__":
    unittest.main()
