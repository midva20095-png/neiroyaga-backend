import base64
import hashlib
import hmac
import time
import unittest

import site_session

SECRET = "test-secret"


def make_token(email):
    exp = int(time.time()) + 3600
    payload = f"{email}|{exp}"
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


class SessionUserTest(unittest.TestCase):
    def test_token_header_is_enough_when_body_has_no_email(self):
        token = make_token("Midva2009@mail.ru")
        email, got = site_session.pick_user("Bearer " + token, "", "", "", "", SECRET, True)
        self.assertEqual(email, "midva2009@mail.ru")
        self.assertEqual(got, token)

    def test_body_token_wins_when_header_is_broken(self):
        token = make_token("midva2009@mail.ru")
        email, got = site_session.pick_user(
            "Bearer broken", "midva2009@mail.ru", token, "", "", SECRET, True)
        self.assertEqual(email, "midva2009@mail.ru")
        self.assertEqual(got, token)

    def test_empty_request_stays_anonymous(self):
        email, got = site_session.pick_user("", "", "", "", "", SECRET, True)
        self.assertEqual(email, "")
        self.assertEqual(got, "")

    def test_query_token_is_not_a_session(self):
        token = make_token("fixture@example.invalid")
        email, got = site_session.pick_user("", "", "", "fixture@example.invalid", token, SECRET, True)
        self.assertEqual(email, "fixture@example.invalid")
        self.assertEqual(got, "")

    def test_new_tokens_carry_password_generation(self):
        token = site_session.issue("fixture@example.invalid", SECRET, 60, now=100, generation=4)
        claims = site_session.claims(token, SECRET, now=101)
        self.assertEqual(claims.generation, 4)
        self.assertEqual(len(base64.urlsafe_b64decode(token).decode().split("|")), 5)


class SessionIdentityTest(unittest.TestCase):
    def test_two_logins_same_second_have_distinct_fingerprints(self):
        a = site_session.issue("Fixture@example.invalid", SECRET, 60, now=100)
        b = site_session.issue("Fixture@example.invalid", SECRET, 60, now=100)
        ca = site_session.claims(a, SECRET, now=101)
        cb = site_session.claims(b, SECRET, now=101)
        self.assertEqual(ca.email, "fixture@example.invalid")
        self.assertEqual(ca.expires, 160)
        self.assertNotEqual(a, b)
        self.assertNotEqual(ca.fingerprint, cb.fingerprint)
        self.assertEqual(site_session.pick_user("Bearer " + a, "", "", "", "", SECRET, True, now=101), (ca.email, a))

    def test_legacy_tokens_and_signed_payload_fingerprint(self):
        token = make_token("Fixture@example.invalid")
        c = site_session.claims(token, SECRET)
        self.assertEqual(c.email, "fixture@example.invalid")
        self.assertEqual(c.fingerprint, hashlib.sha256(base64.urlsafe_b64decode(token)).hexdigest())
        self.assertEqual(site_session.subject(token, SECRET), c.email)

    def test_expiry_tampering_and_invalid_input(self):
        token = site_session.issue("fixture@example.invalid", SECRET, 60, now=100)
        self.assertIsNone(site_session.claims(token, SECRET, now=160))
        self.assertIsNone(site_session.claims(token, "other-secret", now=101))
        raw = base64.urlsafe_b64decode(token).decode().replace("fixture@", "changed@")
        tampered = base64.urlsafe_b64encode(raw.encode()).decode()
        self.assertIsNone(site_session.claims(tampered, SECRET, now=101))
        for invalid in (None, "", "!" + token, "a"*4097, 123):
            self.assertIsNone(site_session.claims(invalid, SECRET, now=101))


if __name__ == "__main__":
    unittest.main()
