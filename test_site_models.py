import unittest

from site_models import dump_off, parse_off, price_factor, sanitize_prices, scaled_amount, visible


class SiteModelsTest(unittest.TestCase):
    def test_empty_store_keeps_models_on(self):
        self.assertEqual(parse_off(None), set())
        self.assertEqual(parse_off(""), set())
        self.assertEqual(parse_off("{"), set())

    def test_off_list_roundtrip(self):
        raw = dump_off(["veo-3-1-lite", "flash", "flash"])
        self.assertEqual(parse_off(raw), {"flash", "veo-3-1-lite"})

    def test_hidden_model_leaves_the_site(self):
        rows = [
            {"id": "flash", "source": "own"},
            {"id": "veo-3-1-fast", "source": "bratukha"},
            {"id": "kie-flux", "source": "kie"},
        ]
        shown = [row["id"] for row in visible(rows, {"veo-3-1-fast"}, True, True)]
        self.assertEqual(shown, ["flash", "kie-flux"])

    def test_missing_key_hides_its_models(self):
        rows = [
            {"id": "suno", "source": "bratukha"},
            {"id": "kie-deepseek", "source": "kie"},
            {"id": "pro", "source": "own"},
        ]
        shown = [row["id"] for row in visible(rows, set(), False, False)]
        self.assertEqual(shown, ["pro"])

    def test_price_override_scales_and_zero_is_free(self):
        self.assertEqual(sanitize_prices({"flash": "0", "nope": 9}, {"flash"}), {"flash": 0})
        self.assertEqual(price_factor(4, None), 1)
        self.assertEqual(scaled_amount(15, price_factor(4, 8)), 30)
        self.assertEqual(scaled_amount(15, price_factor(4, 0)), 0)


if __name__ == "__main__":
    unittest.main()
