import os
import unittest
from unittest.mock import patch

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("TG_ADMIN_CHAT", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)

import main


class GptImageModeTest(unittest.TestCase):
    def test_paid_quality_uses_normal_mode_only(self):
        spec = main.VIDEO_MODELS["gpt-image-2"]
        self.assertNotIn("cheap_first", spec)
        for quality in ("low", "medium", "high", None):
            self.assertEqual(main._image_attempt_modes(spec, quality), ["normal"])

    def test_cheap_flag_cannot_replace_paid_gpt_image(self):
        spec = {"tool": "gpt-image-2", "kind": "image", "cheap_first": True}
        self.assertEqual(main._image_attempt_modes(spec, "medium"), ["normal"])
        self.assertEqual(main._image_attempt_modes(spec, "high"), ["normal"])

    def test_request_sends_selected_quality_with_normal_mode(self):
        with patch.object(main, "_bh_post_operation", return_value="op") as post:
            for quality in ("low", "medium", "high"):
                main._bh_create_image("gpt-image-2", "Красный круг", None, "1:1", "normal", quality)
        sent = [call.args[1] for call in post.call_args_list]
        self.assertEqual([item["mode"] for item in sent], ["normal", "normal", "normal"])
        self.assertEqual([item["quality"] for item in sent], ["low", "medium", "high"])
        self.assertNotIn("cheap", [item["mode"] for item in sent])

    def test_other_image_retries_stay(self):
        banana = main.VIDEO_MODELS["nano-banana"]
        self.assertEqual(main._image_attempt_modes(banana, "normal"), [None, "again"])
        self.assertEqual(main._image_attempt_modes(main.VIDEO_MODELS["grok-image"], "normal"), [None])


if __name__ == "__main__":
    unittest.main()
