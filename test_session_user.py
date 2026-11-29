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


if __name__ == "__main__":
    unittest.main()
