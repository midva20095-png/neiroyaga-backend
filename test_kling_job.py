import unittest

import kling_job


class KlingJobTest(unittest.TestCase):
    def test_standard_is_image_only(self):
        fields = kling_job.build_input(kling_job.STANDARD, "Девушка улыбается", "https://cdn.example.com/a.jpg", duration=5)
        self.assertEqual(fields["mode"], "image")
        self.assertEqual(fields["model"], kling_job.STANDARD)
        self.assertEqual(fields["duration"], "5")
        self.assertEqual(fields["image_url"], "https://cdn.example.com/a.jpg")
        self.assertNotIn("aspect_ratio", fields)
        self.assertNotIn("tail_image_url", fields)

    def test_standard_without_photo_is_rejected(self):
        with self.assertRaises(ValueError):
            kling_job.build_input(kling_job.STANDARD, "Только текст", None)

    def test_pro_can_take_the_last_frame(self):
        fields = kling_job.build_input(
            kling_job.PRO, "Переход", "https://cdn.example.com/a.jpg",
            "https://cdn.example.com/b.jpg", duration=10)
        self.assertEqual(fields["model"], kling_job.PRO)
        self.assertEqual(fields["duration"], "10")
        self.assertEqual(fields["tail_image_url"], "https://cdn.example.com/b.jpg")
        self.assertNotIn("aspect_ratio", fields)

    def test_master_text_has_aspect_and_no_photo_fields(self):
        fields = kling_job.build_input("master", "Ночной город", None, aspect="9:16", duration=5)
        self.assertEqual(fields["mode"], "text")
        self.assertEqual(fields["model"], kling_job.TEXT_MODEL)
        self.assertEqual(fields["aspect_ratio"], "9:16")
        self.assertNotIn("image_url", fields)
        self.assertNotIn("tail_image_url", fields)

    def test_master_photo_does_not_send_aspect(self):
        fields = kling_job.build_input("master", "Поворот головы", "https://cdn.example.com/a.png", aspect="16:9")
        self.assertEqual(fields["mode"], "image")
        self.assertEqual(fields["model"], kling_job.IMAGE_MASTER)
        self.assertNotIn("aspect_ratio", fields)

    def test_short_prompt_gets_a_valid_line(self):
        fields = kling_job.build_input(kling_job.STANDARD, " ", "https://cdn.example.com/a.jpg")
        self.assertGreaterEqual(len(fields["prompt"]), 2)


if __name__ == "__main__":
    unittest.main()
