"""Regression checks for the security remediation. Synthetic data only."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import site_account_backup
import site_auth_guard
import site_file_proxy
import site_media_access
import site_payments
import site_session


SECRET = "fixture-secret"


class PaymentMapTests(unittest.TestCase):
    def test_server_map_ignores_a_browser_credit_count(self):
        gifts = {500: 525, 1000: 1060}
        packages = {150.0: 150}
        self.assertEqual(site_payments.package_credits(500, {}, gift=True, gift_nominals=gifts), 525)
        self.assertEqual(site_payments.package_credits(5000, {}, vip_amount=5000, vip_credits=5500), 5500)
        self.assertEqual(site_payments.package_credits(150, packages), 150)
        self.assertEqual(site_payments.package_credits(250, {}), 250)
        self.assertEqual(site_payments.package_credits(500, {}), 525)
        self.assertIsNone(site_payments.package_credits(150, {}))
        self.assertIsNone(site_payments.package_credits(1, packages))
        self.assertIsNone(site_payments.package_credits(499.5, {}, gift=True, gift_nominals=gifts))


class CapturedPaymentTests(unittest.TestCase):
    def test_agreed_credits_survive_a_later_tariff_and_a_mismatch_is_a_dispute(self):
        public = {250.0: 250, 500.0: 525, 1000.0: 1060, 2500.0: 2750}
        changed = site_payments.resolve_captured_payment(500, {500.0: 400}, {"credits": 525})
        self.assertEqual(changed.action, "credit")
        self.assertEqual(changed.credits, 525)
        forged = site_payments.resolve_captured_payment(500, public, {"credits": 999999})
        self.assertEqual((forged.action, forged.credits), ("credit", 525))
        self.assertEqual(site_payments.credits_for_captured_payment(500, public, {"credits": 999999}), 525)
        self.assertEqual(site_payments.credits_for_captured_payment(500, {}, {"credits": 525}), 525)
        self.assertEqual(site_payments.credits_for_captured_payment(500, {}, {"credits": 999999}), 525)
        unknown = site_payments.resolve_captured_payment(777, {}, {"credits": 999999})
        self.assertEqual(unknown.action, "dispute")
        self.assertEqual(site_payments.package_differences(public), [])
        self.assertEqual(site_payments.package_differences({}), [250.0, 500.0, 1000.0, 2500.0])


class FileProxyTests(unittest.TestCase):
    def test_rejects_open_proxy_targets(self):
        for url in (
            "http://bratuha.ru/a.mp4",
            "https://user:secret@bratuha.ru/a.mp4",
            "https://127.0.0.1/a.mp4",
            "https://169.254.169.254/latest/meta-data",
            "https://evil.example/a.mp4",
            "https://bratuha.ru.evil.example/a.mp4",
        ):
            with self.assertRaises(ValueError):
                site_file_proxy.validate_download_url(url)

    def test_allowlisted_host_must_resolve_outside_private_space(self):
        public = [(2, 1, 6, "", ("1.2.3.4", 443))]
        private = [(2, 1, 6, "", ("10.0.0.8", 443))]
        with patch("site_file_proxy.socket.getaddrinfo", return_value=public):
            self.assertEqual(site_file_proxy.validate_download_url("https://cdn.bratuha.ru/a.mp4"), "https://cdn.bratuha.ru/a.mp4")
        with patch("site_file_proxy.socket.getaddrinfo", return_value=private):
            with self.assertRaises(ValueError):
                site_file_proxy.validate_download_url("https://bratuha.ru/a.mp4")

    def test_download_connects_to_the_checked_address(self):
        public = [(2, 1, 6, "", ("1.2.3.4", 443))]
        seen = []

        def connect(address, timeout=None):
            seen.append(address)
            raise OSError("stop before tls")

        with patch("site_file_proxy.socket.getaddrinfo", return_value=public), \
                patch("site_file_proxy.socket.create_connection", side_effect=connect):
            with self.assertRaises(OSError):
                site_file_proxy.pinned_get("https://cdn.bratuha.ru/a.mp4")
        self.assertEqual(seen, [("1.2.3.4", 443)])


class NetworkLimitTests(unittest.TestCase):
    def test_railway_real_ip_beats_a_forged_forwarded_chain(self):
        request = SimpleNamespace(headers={
            "x-forwarded-for": "203.0.113.9, 198.51.100.20",
            "x-real-ip": "203.0.113.44",
        })
        self.assertEqual(site_auth_guard.client_ip(request), "203.0.113.44")
        self.assertEqual(site_auth_guard.client_network(request), "net:203.0.113.0")
        fallback = SimpleNamespace(headers={"x-forwarded-for": "203.0.113.9, 198.51.100.20"})
        self.assertEqual(site_auth_guard.client_network(fallback), "net:198.51.100.0")
        self.assertEqual(site_auth_guard.client_network("2001:db8:1:2::5"), "net:2001:db8:1:2::")
        self.assertEqual(site_auth_guard.client_network("not-an-ip"), "net:unparsed")


class MediaGrantTests(unittest.TestCase):
    def test_public_prefixes_stay_public_and_private_needs_a_grant(self):
        self.assertEqual(site_media_access.classify("profiles/avatar.webp"), "public")
        self.assertEqual(site_media_access.classify("works/abc.jpg"), "private")
        self.assertEqual(site_media_access.classify("chat/abc.mp4"), "private")
        self.assertEqual(site_media_access.classify("works/a|b.jpg"), "deny")
        token = site_session.issue("owner@example.invalid", SECRET, 3600, now=100, generation=2)
        claims = site_session.claims(token, SECRET, now=101)
        grant = site_media_access.issue_access("works/private.jpg", claims, SECRET, now=101)
        self.assertEqual(site_media_access.read_access(grant, "works/private.jpg", SECRET, now=102),
                         (claims.fingerprint, 2, "owner@example.invalid"))
        self.assertIsNone(site_media_access.read_access(grant, "works/other.jpg", SECRET, now=102))
        self.assertIsNone(site_media_access.read_access(grant, "works/private.jpg", SECRET, now=claims.expires))

    def test_hidden_hall_file_is_not_a_public_object(self):
        import asyncio
        seen = {}

        class Con:
            async def fetchval(self, sql, key):
                seen["sql"] = sql
                seen["key"] = key
                return None

        asyncio.run(site_media_access.object_is_published(Con(), "chat/secret.mp4"))
        self.assertEqual(seen["key"], "chat/secret.mp4")
        self.assertIn("NOT hidden", seen["sql"])


class BackupCompatibilityTests(unittest.TestCase):
    def test_archive_stays_three_fields_and_restore_retires_old_sessions(self):
        self.assertIn("email, credits, password_hash", site_account_backup.QUERY)
        self.assertNotIn("session_generation", site_account_backup.QUERY)
        sql = site_account_backup.restore_sql()
        self.assertIn("session_generation) VALUES ($1, $2, $3, 1)", sql)
        self.assertIn("session_generation = users.session_generation + 1", sql)
        with self.assertRaises(ValueError):
            site_account_backup.restore_sql("users;drop")


if __name__ == "__main__":
    unittest.main()
