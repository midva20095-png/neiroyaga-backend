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
        self.assertIsNone(site_payments.package_credits(150, {}))
        self.assertIsNone(site_payments.package_credits(1, packages))
        self.assertIsNone(site_payments.package_credits(499.5, {}, gift=True, gift_nominals=gifts))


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


class NetworkLimitTests(unittest.TestCase):
    def test_last_forwarded_hop_is_a_wide_bucket(self):
        request = SimpleNamespace(headers={"x-forwarded-for": "203.0.113.9, 198.51.100.20"})
        self.assertEqual(site_auth_guard.client_network(request), "net:198.51.100.0")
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


class BackupCompatibilityTests(unittest.TestCase):
    def test_archive_stays_three_fields_and_restore_bumps_generation(self):
        self.assertIn("email, credits, password_hash", site_account_backup.QUERY)
        self.assertNotIn("session_generation", site_account_backup.QUERY)
        self.assertIn("session_generation = session_generation + 1", site_account_backup.RESTORE_SESSION_BUMP)


if __name__ == "__main__":
    unittest.main()
