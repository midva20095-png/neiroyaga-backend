import unittest

import bratukha_text
import neon_text


FX = {"day": "2026-12-17", "rate": "1"}
STREAM = "\n".join([
    'data: {"choices":[{"delta":{"content":"ок"},"finish_reason":null}]}',
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
    'data: {"choices":[],"usage":{"prompt_tokens":13,"completion_tokens":5,"total_tokens":18}}',
    "data: [DONE]",
])


class BratukhaTextTest(unittest.TestCase):
    def test_catalog_skips_models_the_site_already_has(self):
        self.assertEqual(len(bratukha_text.MODELS), 13)
        for key in ("gpt-6.3-astra", "gpt-6.2-sol", "claude-opus-5-5", "kimi-k3", "grok-4.7",
                    "claude-sonnet-5-5", "kimi-k3-1-pro", "deepseek-v4.1-flash", "kie-deepseek",
                    "gpt-6-luna-economy"):
            self.assertNotIn(key, bratukha_text.MODELS)
        self.assertTrue(set(bratukha_text.MODELS).isdisjoint(neon_text.MODELS))
        for key, spec in bratukha_text.MODELS.items():
            self.assertLessEqual(spec["cap"] * 100, 8000)
            row = bratukha_text.public_row(key)
            self.assertTrue(row["metered"])
            self.assertEqual(row["photo"], "forbidden")
            self.assertEqual(row["credits"], spec["cap"])
        self.assertGreater(bratukha_text.MODELS["claude-fable-5.1"]["cap"] * 100, 4000)

    def test_rubles_are_marked_up_three_times_and_rounded_up(self):
        bill = bratukha_text.price(
            {"usage": {"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18}}, FX, "gpt-6-luna")
        self.assertEqual(bill["amount"], 1)
        self.assertEqual(bill["facts"]["markup"], 3)
        self.assertEqual(bill["facts"]["currency"], "RUB")
        exact = bratukha_text.price(
            {"usage": {"prompt_tokens": 1_000_000, "completion_tokens": 1, "total_tokens": 1_000_001,
                       "completion_tokens_details": {"reasoning_tokens": 1}}}, FX, "qwen3.5-9b")
        self.assertEqual(exact["amount"], bratukha_text._sparks_raw(1_000_000 * 10 + 30))
        self.assertEqual(bratukha_text._sparks_raw(1_000_000), 300)
        with self.assertRaises(neon_text.NeonError):
            bratukha_text.price({"usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 99}}, FX, "gpt-6-luna")

    def test_stream_keeps_usage_and_sends_no_tools(self):
        parsed = neon_text.parse(STREAM, "chat")
        self.assertEqual(parsed["text"], "ок")
        self.assertEqual(bratukha_text.price(parsed, FX, "gpt-6-luna")["amount"], 1)
        captured = {}

        def post(url, json=None, headers=None, timeout=None, allow_redirects=None):
            captured["url"] = url
            captured["json"] = json
            class Response:
                status_code = 200
                text = STREAM
            return Response()

        original = neon_text.requests.post
        neon_text.requests.post = post
        try:
            bratukha_text.complete("https://bratuha.ru/api/v1", "token", "Привет",
                                   {"turns": [], "maxOutputTokens": 256}, "gpt-6-luna")
        finally:
            neon_text.requests.post = original
        self.assertEqual(captured["url"], "https://bratuha.ru/api/v1/chat/completions")
        self.assertEqual(captured["json"]["model"], "gpt-6-luna")
        self.assertEqual(captured["json"]["stream_options"], {"include_usage": True})
        self.assertNotIn("tools", captured["json"])

    def test_long_fable_reserve_fits_the_ledger_ceiling(self):
        plan = bratukha_text.budget("а" * 4000, [], 100, FX, "claude-fable-5.1")
        self.assertGreater(plan["hold"], 4000)
        self.assertLessEqual(plan["hold"], 8000)
        self.assertLessEqual(plan["hold"], bratukha_text.MODELS["claude-fable-5.1"]["cap"] * 100)


if __name__ == "__main__":
    unittest.main()
