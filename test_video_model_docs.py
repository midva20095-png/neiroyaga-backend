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
                     "seedance-1-0", "seedance-2-0-apimart", "pruna-ai-p-video-2-pro", "sora-2",
                     "wan-4-0-480", "wan-4-0-720", "wan-4-0-1080",
                     "kling-4-0-720", "kling-4-0-1080",
                     "wan-2-2-animate", "wan-2-2-replace"):
            self.assertEqual(extra[slug], main._public_video_model(slug))

    def test_new_video_prices_are_triple_bratukha(self):
        self.assertEqual(main._video_cost("wan-4-0-480", 5), 90)
        self.assertEqual(main._video_cost("wan-4-0-480", 45), 810)
        self.assertEqual(main._video_cost("wan-4-0-720", 10), 360)
        self.assertEqual(main._video_cost("wan-4-0-1080", 5), 360)
        self.assertEqual(main._video_cost("kling-4-0-720", 5), 360)
        self.assertEqual(main._video_cost("kling-4-0-1080", 30), 3240)
        self.assertEqual(main._video_cost("wan-2-2-animate", 6, "480p"), 144)
        self.assertEqual(main._video_cost("wan-2-2-animate", 6, "720p"), 288)
        self.assertEqual(main._video_cost("wan-2-2-replace", 5, "480p"), 120)

    def test_wan4_text_and_frames(self):
        text = self._fields("wan-4-0-480", "Ночной рынок", None, "9:16", 45)
        self.assertEqual(text["tool"], "wan-4-0")
        self.assertEqual(text["fields"]["happywan_generation_type"], "text")
        self.assertEqual(text["fields"]["aspect_ratio"], "9:16")
        self.assertEqual(text["fields"]["resolution"], "480p")
        self.assertEqual(text["fields"]["duration"], 45)
        self.assertEqual(text["fields"]["mode"], "normal")
        self.assertIs(text["fields"]["audio"], True)
        self.assertNotIn("first_frame_url", text["fields"])
        frames = self._fields("wan-4-0-1080", "Поворот", ["https://cdn.example.com/a.jpg", "https://cdn.example.com/b.jpg"], "16:9", 5)
        self.assertEqual(frames["fields"]["happywan_generation_type"], "frames")
        self.assertEqual(frames["fields"]["first_frame_url"], "https://cdn.example.com/a.jpg")
        self.assertEqual(frames["fields"]["last_frame_url"], "https://cdn.example.com/b.jpg")
        self.assertEqual(frames["fields"]["resolution"], "1080p")
        self.assertNotIn("aspect_ratio", frames["fields"])
        one = self._fields("wan-4-0-720", "Поворот", "https://cdn.example.com/a.jpg", "16:9", 10)
        self.assertEqual(one["fields"]["happywan_generation_type"], "frames")
        self.assertEqual(one["fields"]["first_frame_url"], "https://cdn.example.com/a.jpg")
        self.assertNotIn("last_frame_url", one["fields"])
        self.assertNotIn("aspect_ratio", one["fields"])

    def test_kling4_text_and_image(self):
        text = self._fields("kling-4-0-720", "Кораблик", None, "1:1", 10)
        self.assertEqual(text["tool"], "kling-4-0")
        self.assertEqual(set(text["fields"]), {"generation_type", "prompt", "resolution", "duration", "text_aspect_ratio"})
        self.assertEqual(text["fields"]["generation_type"], "text")
        self.assertEqual(text["fields"]["text_aspect_ratio"], "1:1")
        self.assertEqual(text["fields"]["resolution"], "720p")
        self.assertEqual(text["fields"]["duration"], 10)
        image = self._fields("kling-4-0-1080", "Ветер", ["https://cdn.example.com/a.png", "https://cdn.example.com/b.png"], "9:16", 5)
        self.assertEqual(image["fields"]["generation_type"], "image")
        self.assertEqual(image["fields"]["image"], "https://cdn.example.com/a.png")
        self.assertEqual(image["fields"]["last_image"], "https://cdn.example.com/b.png")
        self.assertIs(image["fields"]["use_last_image"], True)
        self.assertEqual(image["fields"]["aspect_ratio"], "9:16")
        self.assertEqual(image["fields"]["resolution"], "1080p")
        self.assertNotIn("prompt", image["fields"])
        self.assertTrue(main.VIDEO_MODELS["kling-4-0-720"]["no_webp"])

    def test_motion_request_uses_photo_and_video(self):
        sent = {}

        def grab(tool, fields, timeout=30):
            sent["tool"] = tool
            sent["fields"] = fields
            sent["timeout"] = timeout
            return "op-1"

        original = main._bh_post_operation
        main._bh_post_operation = grab
        try:
            self.assertEqual(main._bh_create_motion(
                "https://cdn.example.com/face.jpg", "https://cdn.example.com/dance.mp4",
                "Естественная мимика", "720p", "replace"), "op-1")
        finally:
            main._bh_post_operation = original
        self.assertEqual(sent["tool"], "wan-2-2-animate")
        self.assertEqual(sent["timeout"], 90)
        self.assertEqual(sent["fields"]["mode"], "replace")
        self.assertEqual(sent["fields"]["image"], "https://cdn.example.com/face.jpg")
        self.assertEqual(sent["fields"]["video"], "https://cdn.example.com/dance.mp4")
        self.assertEqual(sent["fields"]["resolution"], "720p")
        self.assertEqual(sent["fields"]["prompt"], "Естественная мимика")
        self.assertTrue(main.VIDEO_MODELS["wan-2-2-animate"]["motion"])
        self.assertEqual(main.VIDEO_MODELS["wan-2-2-replace"]["amode"], "replace")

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

    def _fields(self, slug, prompt, image, aspect, duration):
        sent = {}

        def grab(tool, fields, timeout=30):
            sent["tool"] = tool
            sent["fields"] = fields
            return "op-1"

        original = main._bh_post_operation
        main._bh_post_operation = grab
        try:
            self.assertEqual(main._bh_create(slug, prompt, image, aspect, duration), "op-1")
        finally:
            main._bh_post_operation = original
        return sent

    def _input(self, slug, prompt, image, aspect, duration):
        sent = self._fields(slug, prompt, image, aspect, duration)
        self.assertEqual(sent["tool"], slug)
        return sent["fields"]


if __name__ == "__main__":
    unittest.main()
