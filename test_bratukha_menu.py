import os
import unittest

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("TG_ADMIN_CHAT", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)

import bratukha_images
import main


class BratukhaMenuTest(unittest.TestCase):
    def test_new_models_are_in_the_menu_and_old_ones_stay(self):
        old = {"nano-banana", "gpt-image-2", "grok-image", "seedream-4-5", "wan-2-7-image"}
        for slug in old:
            self.assertIn(slug, main.VIDEO_MODELS)
            self.assertNotIn("full", main.VIDEO_MODELS[slug])
        added = set(bratukha_images.CATALOG)
        self.assertTrue(added.isdisjoint(old))
        for slug in added:
            spec = main.VIDEO_MODELS[slug]
            self.assertTrue(spec.get("full"))
            self.assertEqual(spec["kind"], "image")
            self.assertEqual(spec["tool"], slug)
            public = {row["key"]: row["values"] for row in spec["controls"] if row["type"] == "enum"}
            for node in bratukha_images._nodes(slug):
                if node["kind"] != "enum":
                    continue
                values = node["enum"]
                if slug == "midjourney" and node["key"] == "generation_type":
                    values = [item for item in values if item not in ("upscale", "remix")]
                self.assertEqual(public[node["key"]], values)

    def test_full_job_sends_the_built_request(self):
        body = bratukha_images.build("z-image", "Красный круг", [], {})
        seen = {}

        def post(slug, payload):
            seen["slug"] = slug
            seen["payload"] = payload
            return "op-1"

        async def wait_all(op_id, timeout, every, job):
            self.assertEqual(op_id, "op-1")
            return ["https://cdn.example.com/out.png"]

        job = {"email": "a@b.c", "model": "z-image", "prompt": "Красный круг", "bh_input": body, "cost": 3}
        main._video_jobs["job-1"] = job
        orig_post, orig_wait = main._bh_post_operation, main._bh_wait_all
        orig_remember, orig_finish, orig_chat = main._remember_provider, main._finish_generation, main._remember_chat
        orig_work = main.remember_work
        try:
            main._bh_post_operation = post
            main._bh_wait_all = wait_all

            async def remember(job_id, op_id):
                return True

            async def finish(job_id, urls):
                seen["finished"] = urls

            async def chat(job):
                return None

            main._remember_provider = remember
            main._finish_generation = finish
            main._remember_chat = chat
            main.remember_work = lambda *args, **kwargs: None
            import asyncio
            asyncio.run(main._video_worker("job-1"))
        finally:
            main._bh_post_operation = orig_post
            main._bh_wait_all = orig_wait
            main._remember_provider = orig_remember
            main._finish_generation = orig_finish
            main._remember_chat = orig_chat
            main.remember_work = orig_work
            main._video_jobs.pop("job-1", None)
        self.assertEqual(seen["slug"], "z-image")
        self.assertEqual(seen["payload"]["prompt"], body["prompt"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["urls"], ["https://cdn.example.com/out.png"])


if __name__ == "__main__":
    unittest.main()
