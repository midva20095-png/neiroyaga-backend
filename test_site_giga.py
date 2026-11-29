import pathlib
import unittest

import site_giga
from site_models import visible

ADMIN = pathlib.Path(__file__).with_name("admin_panel.html")


class SiteGigaTest(unittest.TestCase):
    def test_four_models_match_the_bot(self):
        ids = [item["id"] for item in site_giga.MODELS]
        self.assertEqual(ids, ["giga-lite", "giga-pro", "giga-max", "giga-ultra"])
        self.assertEqual(site_giga.by_id("giga-lite")["api"], "GigaChat-2")
        self.assertEqual(site_giga.by_id("giga-lite")["credits"], 0)
        self.assertEqual(site_giga.by_id("giga-pro")["credits"], 4)
        self.assertEqual(site_giga.by_id("giga-max")["credits"], 10)
        self.assertEqual(site_giga.by_id("giga-ultra")["credits"], 15)

    def test_admin_price_and_empty_limit(self):
        saved = site_giga.sanitize({
            "giga-pro": {"cost": "15", "limit": ""},
            "giga-max": {"cost": 20, "limit": 3},
            "flash": {"cost": 4},
        })
        self.assertEqual(saved["giga-pro"], {"cost": 15, "limit": None})
        self.assertNotIn("flash", saved)
        live = site_giga.apply_saved(site_giga.by_id("giga-pro"), saved["giga-pro"])
        self.assertEqual(live["credits"], 15)
        self.assertIsNone(live["limit"])
        self.assertEqual(site_giga.public_row(live)["min_price"], 15)

    def test_chat_memory_keeps_the_new_question(self):
        turns = site_giga.messages("как меня зовут", [{"role": "user", "text": "меня зовут Влад"}, {"role": "model", "text": "Запомнила"}])
        self.assertEqual(turns[-1], {"role": "user", "content": "как меня зовут"})
        self.assertIn("Влад", turns[0]["content"])

    def test_missing_key_hides_only_sber(self):
        rows = [
            {"id": "flash", "source": "own"},
            {"id": "giga-lite", "source": "giga"},
            {"id": "kie-deepseek", "source": "kie"},
        ]
        shown = [row["id"] for row in visible(rows, set(), True, True, False)]
        self.assertEqual(shown, ["flash", "kie-deepseek"])
        shown = [row["id"] for row in visible(rows, {"giga-lite"}, True, True, True)]
        self.assertEqual(shown, ["flash", "kie-deepseek"])

    def test_site_admin_keeps_old_toggles_and_adds_sber_fields(self):
        text = ADMIN.read_text(encoding="utf-8")
        self.assertIn("data-mid", text)
        self.assertIn("data-price", text)
        self.assertIn("data-giga-limit", text)
        self.assertIn("prices: prices", text)
        self.assertIn("'Чат'", text)
        self.assertIn("'Видео'", text)
        self.assertNotIn("'Сбер'", text)


if __name__ == "__main__":
    unittest.main()
