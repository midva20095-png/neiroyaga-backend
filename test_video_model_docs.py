import os
import unittest

import test_chat_catalog

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("TG_ADMIN_CHAT", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)

import main


class VideoModelDocsTest(unittest.TestCase):
    def test_kling_prices_are_triple_bratukha(self):
        self.assertEqual(main._video_cost("kling-2-1-standard", 5), 135)
        self.assertEqual(main._video_cost("kling-2-1-standard", 10), 270)
        self.assertEqual(main._video_cost("kling-2-1-pro", 5), 240)
        self.assertEqual(main._video_cost("kling-2-1-pro", 10), 480)
        self.assertEqual(main._video_cost("kling-2-1-master", 5), 600)
        self.assertEqual(main._video_cost("kling-2-1-master", 10), 1200)

    def test_seedance_and_pruna_prices(self):
        self.assertEqual(main._video_cost("seedance-1-0", 5), 90)
        self.assertEqual(main._video_cost("seedance-1-0", 10), 180)
        self.assertEqual(main._video_cost("seedance-2-0-apimart", 5), 135)
        self.assertEqual(main._video_cost("seedance-2-0-apimart", 10), 270)
        self.assertEqual(main._video_cost("pruna-ai-p-video-2-pro", 5), 105)
        self.assertEqual(main._video_cost("pruna-ai-p-video-2-pro", 10), 210)
        self.assertEqual(main._video_cost("sora-2", 4), 180)

    def test_seedance_1_sends_documented_fields(self):
        text = self._input("seedance-1-0", "Ночной город", None, "9:16", 10)
        self.assertEqual(set(text), {"seedance_generation_type", "model", "prompt", "aspect_ratio", "resolution", "duration"})
        self.assertEqual(text["seedance_generation_type"], "text")
        self.assertEqual(text["model"], "bytedance/v1-pro-text-to-video")
        self.assertEqual(text["aspect_ratio"], "9:16")
        self.assertEqual(text["resolution"], "720p")
        self.assertEqual(text["duration"], "10")
        image = self._input("seedance-1-0", "Поворот головы", "https://cdn.example.com/a.jpg", "16:9", 5)
        self.assertEqual(image["seedance_generation_type"], "image")
        self.assertEqual(image["model"], "bytedance/v1-pro-image-to-video")
        self.assertEqual(image["image_url"], "https://cdn.example.com/a.jpg")
        self.assertEqual(image["duration"], "5")
        self.assertNotIn("aspect_ratio", image)

    def test_seedance_2_is_fast_480p_text(self):
        fields = self._input("seedance-2-0-apimart", "Котёнок на подоконнике", None, "1:1", 5)
        self.assertEqual(fields["seedance_apimart_generation_type"], "text")
        self.assertEqual(fields["seedance_apimart_model_tier"], "fast")
        self.assertEqual(fields["size"], "1:1")
        self.assertEqual(fields["resolution"], "480p")
        self.assertEqual(fields["duration"], 5)
        self.assertIs(fields["generate_audio"], False)
        self.assertNotIn("image_urls", fields)

    def test_fallback_catalog_matches_server_prices(self):
        extra = {item["id"]: item for item in test_chat_catalog.extra_models()}
        for slug in ("kling-2-1-standard", "kling-2-1-pro", "kling-2-1-master",
                     "seedance-1-0", "seedance-2-0-apimart", "pruna-ai-p-video-2-pro", "sora-2"):
            self.assertEqual(extra[slug], main._public_video_model(slug))

    def test_pruna_is_768p_speed_from_photo(self):
        fields = self._input("pruna-ai-p-video-2-pro", "Кот моргает", "https://cdn.example.com/cat.jpg", "16:9", 10)
        self.assertEqual(set(fields), {"generation_type", "prompt", "image", "duration", "resolution", "mode"})
        self.assertEqual(fields["generation_type"], "image")
        self.assertEqual(fields["image"], "https://cdn.example.com/cat.jpg")
        self.assertEqual(fields["duration"], 10)
        self.assertEqual(fields["resolution"], "768p")
        self.assertEqual(fields["mode"], "speed")
        self.assertLessEqual(len(fields["prompt"]), 4000)
        self.assertTrue(main.VIDEO_MODELS["pruna-ai-p-video-2-pro"]["no_aspect"])

    def _input(self, slug, prompt, image, aspect, duration):
        sent = {}

        def grab(tool, fields):
            sent["tool"] = tool
            sent["fields"] = fields
            return "op-1"

        original = main._bh_post_operation
        main._bh_post_operation = grab
        try:
            self.assertEqual(main._bh_create(slug, prompt, image, aspect, duration), "op-1")
        finally:
            main._bh_post_operation = original
        self.assertEqual(sent["tool"], slug)
        return sent["fields"]


if __name__ == "__main__":
    unittest.main()
