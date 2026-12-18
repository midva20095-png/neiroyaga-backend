import unittest

import bratukha_images


class BratukhaImagesTest(unittest.TestCase):
    def test_catalog_keeps_every_documented_choice(self):
        self.assertEqual(len(bratukha_images.CATALOG), 56)
        self.assertTrue(bratukha_images.CATALOG.keys().isdisjoint(
            {"nano-banana", "gpt-image-2", "grok-image", "seedream-4-5", "wan-2-7-image"}))
        models = bratukha_images.video_models()
        for slug, spec in bratukha_images.CATALOG.items():
            public = {row["key"]: row for row in models[slug]["controls"]}
            self._enums(spec["properties"], "", public)
            body = bratukha_images.build(slug, "Красный круг на белом поле", [], {})
            self.assertIn(spec["name"], models[slug]["name"])
            self.assertGreaterEqual(models[slug]["credits"], 1)
            self.assertTrue(body)

    def _enums(self, properties, prefix, public):
        for name, spec in (properties or {}).items():
            key = prefix + name
            if spec.get("type") == "object":
                self._enums(spec.get("properties"), key + ".", public)
                continue
            if spec.get("enum") is None:
                continue
            if name in ("prompt", "brief", "instruction"):
                continue
            self.assertIn(key, public, key)
            values = spec["enum"]
            if key == "generation_type":
                values = [item for item in values if item not in ("upscale", "remix")]
            self.assertEqual(public[key]["values"], values, key)

    def test_choice_replaces_example_without_dropping_other_fields(self):
        body = bratukha_images.build(
            "gpt-image-2-6", "Вывеска «УТРО»", ["https://cdn.example.com/a.jpg", "https://cdn.example.com/b.jpg"],
            {"quality": "max", "resolution": "4k", "model_variant": "sunburst", "output_format": "webp",
             "background": "transparent", "complexity": "low", "mode": "cheap", "moderation": "auto",
             "generation_type": "standard", "output_compression": 40},
            "21:9")
        self.assertEqual(body["quality"], "max")
        self.assertEqual(body["resolution"], "4k")
        self.assertEqual(body["model_variant"], "sunburst")
        self.assertEqual(body["output_format"], "webp")
        self.assertEqual(body["background"], "transparent")
        self.assertEqual(body["complexity"], "low")
        self.assertEqual(body["size"], "21:9")
        self.assertEqual(body["output_compression"], 40)
        self.assertEqual(body["image_urls"], ["https://cdn.example.com/a.jpg", "https://cdn.example.com/b.jpg"])
        self.assertEqual(body["prompt"], "Вывеска «УТРО»")

    def test_sample_file_from_docs_is_not_sent(self):
        body = bratukha_images.build("ideogram-character", "Герой на рынке", [], {})
        self.assertNotIn("reference_image_urls", body)

    def test_required_character_photo_gets_the_upload(self):
        body = bratukha_images.build(
            "ideogram-character", "Герой на рынке",
            ["https://cdn.example.com/face.jpg", "https://cdn.example.com/style.jpg"], {})
        self.assertEqual(body["reference_image_urls"], ["https://cdn.example.com/face.jpg"])
        self.assertEqual(body["image_urls"], ["https://cdn.example.com/style.jpg"])

    def test_midjourney_edit_sends_only_that_operation(self):
        body = bratukha_images.build(
            "midjourney", "Сделать небо красным", ["https://cdn.example.com/a.jpg"],
            {"generation_type": "edits"})
        self.assertEqual(body["generation_type"], "edits")
        self.assertNotIn("imagine", body)
        self.assertEqual(body["edits"]["prompt"], "Сделать небо красным")
        self.assertEqual(body["edits"]["image_url"], "https://cdn.example.com/a.jpg")

    def test_midjourney_nested_prompt_and_version(self):
        body = bratukha_images.build("midjourney", "Кот в свитере", [], {"mj.version": "9", "speed": "turbo"})
        self.assertEqual(body["imagine"]["prompt"], "Кот в свитере")
        self.assertEqual(body["mj"]["version"], "9")
        self.assertEqual(body["speed"], "turbo")
        self.assertEqual(body["mj"]["size"], "1:1")

    def test_unknown_choice_is_rejected(self):
        with self.assertRaises(bratukha_images.ChoiceError):
            bratukha_images.build("wan-2-6-image", "Круг", [], {"aspect_ratio": "99:1"})

    def test_single_photo_fills_the_field_the_mode_requires(self):
        photo = "https://cdn.example.com/a.jpg"
        mask = bratukha_images.build("gpt-image-2-6", "Круг", [photo], {"generation_type": "mask"})
        self.assertEqual(mask["mask_url"], photo)
        self.assertEqual(mask["mode"], "normal")
        gif = bratukha_images.build("gpt-image-2-6", "Круг", [], {"output_format": "gif"})
        self.assertEqual(gif["output_format"], "gif")
        self.assertEqual(gif["mode"], "cheap")
        krea = bratukha_images.build("krea-3", "Круг", [], {"resolution": "4k"})
        self.assertEqual(krea["resolution"], "4k")
        self.assertEqual(krea["mode"], "cheap")
        turbo = bratukha_images.build("midjourney", "Круг", [], {"speed": "turbo"})
        self.assertEqual(turbo["mj"]["version"], "9")
        style = bratukha_images.build("midjourney", "Круг", [photo], {"use_sref": True})
        self.assertEqual(style["mj"]["sref"], photo)

    def test_markup_rounds_up(self):
        self.assertEqual(bratukha_images.credits(1.5), 5)
        self.assertEqual(bratukha_images.credits(0.5), 2)
        self.assertEqual(bratukha_images.credits(2), 6)


if __name__ == "__main__":
    unittest.main()
