import json
import unittest

import neon_text


FX = {"day": "2026-12-15", "asOf": "2026-12-15", "rate": "83.4818"}
XML = '<ValCurs Date="15.12.2026"><Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Value>83,4818</Value></Valute></ValCurs>'
USAGE = {"promptTokenCount": 1000, "candidatesTokenCount": 400, "thinkingTokenCount": 100, "totalTokenCount": 1500}


def chunk(text, finish=None):
    candidate = {"content": {"parts": [{"thought": True, "text": "hidden"}, {"text": text}]}}
    if finish:
        candidate["finishReason"] = finish
    return {"candidates": [candidate]}


def data(item):
    return "data: " + json.dumps(item, ensure_ascii=False) + "\r\n\r\n"


STREAM = data(chunk("Ответ ")) + data(chunk("готов", "STOP")) + data({"credits_consumed": 0.84, "usageMetadata": USAGE}) + "data: [DONE]\n\n"


class NeonSparkTest(unittest.TestCase):
    def test_cbr_day_and_rate(self):
        from datetime import datetime, timezone
        stamp = datetime(2026, 12, 14, 21, 1, tzinfo=timezone.utc).timestamp() * 1000
        self.assertEqual(neon_text.day_at(stamp), "2026-12-15")
        self.assertEqual(neon_text.parse_cbr(XML, FX["day"]), FX)
        for day in ("2026-12-14", "2027-01-01"):
            with self.assertRaises(neon_text.NeonError):
                neon_text.parse_cbr(XML, day)
        with self.assertRaises(neon_text.NeonError):
            neon_text.parse_cbr(XML.replace("USD", "EUR"), FX["day"])

    def test_kie_credits_round_up_once(self):
        expected = [(0.01, 2), (1, 126), ("0.001", 1), (0.84, 106), (2, 251)]
        for raw, sparks in expected:
            self.assertEqual(neon_text.price({"credits_consumed": raw, "usageMetadata": USAGE}, FX)["amount"], sparks)
        for raw in (0, None, "", False, "foo", -1, "-2"):
            with self.assertRaises(neon_text.NeonError):
                neon_text.price({"credits_consumed": raw}, FX)

    def test_markup_three_uses_the_rate_once(self):
        bill = neon_text.price({"credits_consumed": "2.00", "usageMetadata": USAGE}, {**FX, "rate": "100"})
        self.assertEqual(bill["amount"], 300)
        self.assertEqual(bill["facts"]["markup"], 3)
        self.assertEqual(bill["facts"]["provider"], "kie")
        cached = {**USAGE, "cachedContentTokenCount": 500}
        self.assertEqual(neon_text.price({"credits_consumed": 0.84, "usageMetadata": cached}, FX)["amount"], 106)

    def test_token_fallback_counts_cache_once(self):
        plain = neon_text.price({"usageMetadata": USAGE}, FX)
        self.assertEqual(plain["amount"], 106)
        cached = neon_text.price({"usageMetadata": {**USAGE, "cachedContentTokenCount": 500}}, FX)
        self.assertEqual(cached["facts"]["microKieCredits"], 726000)
        self.assertEqual(cached["amount"], 91)
        with self.assertRaises(neon_text.NeonError):
            neon_text.price({"usageMetadata": {**USAGE, "cachedContentTokenCount": 1001}}, FX)
        with self.assertRaises(neon_text.NeonError):
            neon_text.price({"usageMetadata": {**USAGE, "totalTokenCount": 1400}}, FX)

    def test_stream_hides_thoughts_and_rejects_a_cut_body(self):
        parsed = neon_text.parse(STREAM)
        self.assertEqual(parsed["text"], "Ответ готов")
        self.assertEqual(parsed["credits_consumed"], 0.84)
        self.assertFalse(parsed["limited"])
        limited = neon_text.parse({**chunk("код", "MAX_TOKENS"), "credits_consumed": 0.5})
        self.assertTrue(limited["limited"])
        with self.assertRaises(neon_text.NeonError):
            neon_text.parse(STREAM.split("[DONE]")[0])

    def test_budget_stays_inside_five_credits(self):
        plan = neon_text.budget("Вопрос", [], 100, FX)
        self.assertEqual(plan["maxOutputTokens"], 1800)
        self.assertLessEqual(plan["hold"], 500)
        with self.assertRaises(neon_text.NeonError):
            neon_text.budget("текст", [], 0.001, FX)

    def test_credit_view_keeps_whole_credits_as_integers(self):
        self.assertEqual(neon_text.credit_view(10, 0), 10)
        self.assertIsInstance(neon_text.credit_view(10, 0), int)
        self.assertEqual(neon_text.credit_view(8, 94), 8.94)

    def test_hydrogen_token_rates_are_lower_and_have_no_tools(self):
        hydrogen = neon_text.price({"usageMetadata": USAGE}, FX, "gemini-4-hydrogen")
        neon = neon_text.price({"usageMetadata": USAGE}, FX)
        self.assertEqual(hydrogen["facts"]["microKieCredits"], 1000 * 120 + 500 * 600)
        self.assertEqual(hydrogen["facts"]["model"], "gemini-4-hydrogen")
        self.assertLess(hydrogen["amount"], neon["amount"])
        cached = neon_text.price({"usageMetadata": {**USAGE, "cachedContentTokenCount": 500}}, FX, "gemini-4-hydrogen")
        self.assertEqual(cached["facts"]["microKieCredits"], 500 * 120 + 500 * 6 + 500 * 600)
        plan = neon_text.budget("Вопрос", [], 100, FX, "gemini-4-hydrogen")
        self.assertEqual(plan["maxOutputTokens"], 1800)
        self.assertLessEqual(plan["hold"], 500)
        row = neon_text.public_row("gemini-4-hydrogen")
        self.assertTrue(row["metered"])
        self.assertEqual(row["credits"], 5)
        self.assertNotIn("KIE", row["desc"])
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
            parsed = neon_text.complete("https://api.kie.ai", "token", "Привет", {"turns": [], "maxOutputTokens": 256}, "gemini-4-hydrogen")
        finally:
            neon_text.requests.post = original
        self.assertEqual(parsed["text"], "Ответ готов")
        self.assertEqual(captured["url"], "https://api.kie.ai/gemini/v1/models/gemini-4-hydrogen:streamGenerateContent")
        self.assertNotIn("tools", captured["json"])
        self.assertFalse(captured["json"]["generationConfig"]["thinkingConfig"]["includeThoughts"])

    def test_history_becomes_pairs(self):
        turns = neon_text.turns_from_history([
            {"role": "user", "text": "Привет"},
            {"role": "model", "text": "Здравствуйте"},
            {"role": "user", "text": "Ещё"},
        ])
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["question"], "Привет")
        self.assertEqual(turns[0]["answer"], "Здравствуйте")

    def test_catalog_prices_deepseek_from_the_kie_page(self):
        self.assertNotIn("deepseek-v4-1-flash", neon_text.MODELS)
        deep = neon_text.MODELS["kie-deepseek"]
        self.assertEqual(len(neon_text.MODELS), 26)
        self.assertEqual(deep["api"], "deepseek-v4-1-flash")
        self.assertEqual(deep["path"], "/openai/v1/responses")
        self.assertEqual((deep["input"], deep["cache"], deep["output"], deep["unit"]), (240, 5, 950, 10_000_000))
        self.assertEqual(deep["effort"], "none")
        self.assertEqual(deep["cap"], 5)
        logged = neon_text.price({"credits_consumed": "0.01"}, {"day": "2026-12-17", "rate": "83.7233"}, "kie-deepseek")
        self.assertEqual(logged["amount"], 2)
        fresh = neon_text.price({"usage": {"input_tokens": 1_000_000, "output_tokens": 1}}, FX, "kie-deepseek")
        self.assertEqual(fresh["facts"]["microKieCredits"], 1_000_000 * 240 + 950)
        self.assertEqual(fresh["facts"]["unit"], 10_000_000)
        cached = neon_text.price({"usage": {
            "input_tokens": 1_000_000, "output_tokens": 1,
            "input_tokens_details": {"cached_tokens": 1_000_000},
        }}, FX, "kie-deepseek")
        self.assertEqual(cached["facts"]["microKieCredits"], 1_000_000 * 5 + 950)
        body = neon_text._request_body(deep, "привет", {"turns": [], "maxOutputTokens": 256})
        self.assertEqual(body["model"], "deepseek-v4-1-flash")
        self.assertEqual(body["reasoning"], {"effort": "none"})
        self.assertNotIn("tools", body)
        other = neon_text._request_body(neon_text.MODELS["kimi-k3"], "привет", {"turns": [], "maxOutputTokens": 256})
        self.assertNotIn("reasoning", other)
        for gone in ("gemini-4-carbon", "gemini-4-argon", "gemini-3-8-flash", "gemini-3-6-flash",
                     "gemini-3.1-pro", "gemini-3-pro", "claude-haiku-5-5", "claude-opus-4-6", "claude-opus-4-5"):
            self.assertNotIn(gone, neon_text.MODELS)
        self.assertEqual(neon_text.MODELS["gemini-4-neon"]["cap"], 5)
        self.assertEqual(neon_text.MODELS["gemini-4-hydrogen"]["cap"], 5)
        self.assertGreater(neon_text.MODELS["claude-fable-5"]["cap"], 5)
        self.assertLessEqual(neon_text.MODELS["claude-fable-5"]["cap"] * 100, 4000)
        for key, spec in neon_text.MODELS.items():
            row = neon_text.public_row(key)
            self.assertTrue(row["metered"])
            self.assertEqual(row["min_price"], 0.01)
            self.assertEqual(row["credits"], spec["cap"])
            self.assertNotIn("до ", row["desc"])
            self.assertNotIn("tools", spec)
            if key == "kie-deepseek":
                self.assertEqual(row["photo"], "forbidden")
                self.assertNotIn("files", row)
                self.assertFalse(spec["images"])
                self.assertFalse(spec["docs"])
            else:
                self.assertEqual(row["photo"], "optional")
                self.assertTrue(row["files"])
                self.assertIn("от 0,01 кр.", row["desc"])
                self.assertTrue(spec["images"])
                self.assertTrue(spec["docs"])
                self.assertTrue(spec["native_pdf"])
        chat = neon_text.price({"usage": {
            "prompt_tokens": 1000, "completion_tokens": 400,
            "prompt_tokens_details": {"cached_tokens": 200},
            "completion_tokens_details": {"reasoning_tokens": 50},
            "total_tokens": 1400}}, FX, "gpt-5-2")
        self.assertEqual(chat["facts"]["microKieCredits"], 1000 * 875 + 400 * 7000)
        half = neon_text.price({"usage": {"prompt_tokens": 1000, "completion_tokens": 400}}, FX, "gpt-5-2")
        self.assertEqual(half["facts"]["microKieCredits"], 1000 * 875 + 400 * 7000)
        self.assertEqual(half["facts"]["unit"], 10_000_000)
        self.assertEqual(half["amount"], neon_text.sparks((1000 * 875 + 400 * 7000, 10_000_000), FX["rate"]))
        claude = neon_text.price({"usage": {"input_tokens": 1000, "output_tokens": 400}}, FX, "claude-haiku-4-5")
        self.assertEqual(claude["facts"]["microKieCredits"], 1000 * 55 + 400 * 285)
        grok = neon_text.price({"usage": {
            "input_tokens": 1000, "output_tokens": 400,
            "output_tokens_details": {"reasoning_tokens": 100}}}, FX, "grok-4-7")
        self.assertEqual(grok["facts"]["microKieCredits"], 1000 * 160 + 400 * 480)
        with self.assertRaises(neon_text.NeonError):
            neon_text.price({"usage": {"input_tokens": 1000, "output_tokens": 400, "cache_creation_input_tokens": 10}}, FX, "claude-haiku-4-5")

    def test_other_families_hide_reasoning_and_send_no_tools(self):
        chat = "\n".join([
            'data: {"choices":[{"delta":{"content":"Готово"},"finish_reason":null}]}',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12},"credits_consumed":0.02}',
            "data: [DONE]",
        ])
        parsed = neon_text.parse(chat, "chat")
        self.assertEqual(parsed["text"], "Готово")
        self.assertEqual(parsed["credits_consumed"], 0.02)
        claude = "\n".join([
            'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"скрыто"}}',
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Готово"}}',
            'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":2},"credits_consumed":0.02}',
            'data: {"type":"message_stop"}',
        ])
        parsed = neon_text.parse(claude, "claude")
        self.assertEqual(parsed["text"], "Готово")
        self.assertNotIn("скрыто", parsed["text"])
        reply = "\n".join([
            'data: {"type":"response.output_text.delta","delta":"Готово"}',
            'data: {"type":"response.reasoning_summary_text.delta","delta":"скрыто"}',
            'data: {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":10,"output_tokens":2},"credits_consumed":0.02}}',
        ])
        parsed = neon_text.parse(reply, "responses")
        self.assertEqual(parsed["text"], "Готово")
        with self.assertRaises(neon_text.NeonError):
            neon_text.parse(claude.replace('message_stop"}', 'message_start"}'), "claude")
        long = neon_text.budget("а" * 4000, [], 100, FX, "claude-fable-5")
        self.assertGreater(long["hold"], 500)
        self.assertLessEqual(long["hold"], neon_text.MODELS["claude-fable-5"]["cap"] * 100)
        captured = {}

        def post(url, json=None, headers=None, timeout=None, allow_redirects=None):
            captured.setdefault("calls", []).append((url, json))
            class Response:
                status_code = 200
                text = chat if "gpt-5-2" in url else claude if "claude" in url else reply
            return Response()

        original = neon_text.requests.post
        neon_text.requests.post = post
        try:
            neon_text.complete("https://api.kie.ai", "token", "Привет", {"turns": [], "maxOutputTokens": 256}, "gpt-5-2")
            neon_text.complete("https://api.kie.ai", "token", "Привет", {"turns": [], "maxOutputTokens": 256}, "claude-haiku-4-5")
            neon_text.complete("https://api.kie.ai", "token", "Привет", {"turns": [], "maxOutputTokens": 256}, "grok-4-7")
        finally:
            neon_text.requests.post = original
        chat_call, haiku, grok_call = captured["calls"]
        self.assertEqual(chat_call[0], "https://api.kie.ai/gpt-5-2/v1/chat/completions")
        self.assertEqual(chat_call[1]["max_tokens"], 256)
        self.assertNotIn("tools", chat_call[1])
        self.assertEqual(haiku[0], "https://api.kie.ai/claude/v1/messages")
        self.assertEqual(haiku[1]["model"], "claude-haiku-4-5")
        self.assertNotIn("tools", haiku[1])
        self.assertEqual(grok_call[0], "https://api.kie.ai/grok/v1/responses")
        self.assertEqual(grok_call[1]["model"], "grok-4-7")
        self.assertEqual(grok_call[1]["max_output_tokens"], 256)
        self.assertNotIn("tools", grok_call[1])

    def test_photo_and_pdf_reach_kie_and_deepseek_stays_text(self):
        import base64
        jpeg = base64.b64encode(b"\xff\xd8\xff\x00").decode()
        pdf = base64.b64encode(b"%PDF-1.4\n").decode()
        note, parts, extra = neon_text.prepare_files([
            {"mimeType": "image/jpeg", "data": jpeg, "name": "photo.jpg"},
            {"mimeType": "application/pdf", "data": pdf, "name": "note.pdf"},
        ], "gemini-4-neon")
        self.assertEqual(note, "")
        self.assertEqual([item["kind"] for item in parts], ["image", "pdf"])
        self.assertGreaterEqual(extra, 4000)
        body = neon_text._request_body(neon_text.MODELS["gemini-4-neon"], "что тут",
                                        {"turns": [], "maxOutputTokens": 256}, parts)
        self.assertIn("inline_data", body["contents"][-1]["parts"][0])
        self.assertEqual(body["contents"][-1]["parts"][1]["inline_data"]["mime_type"], "application/pdf")
        self.assertNotIn("tools", body)
        claude = neon_text._request_body(neon_text.MODELS["claude-haiku-4-5"], "что тут",
                                          {"turns": [], "maxOutputTokens": 256}, parts)
        self.assertEqual(claude["messages"][-1]["content"][0]["type"], "image")
        self.assertEqual(claude["messages"][-1]["content"][1]["type"], "document")
        reply = neon_text._request_body(neon_text.MODELS["gpt-6-astra"], "что тут",
                                         {"turns": [], "maxOutputTokens": 256}, parts)
        kinds = [item["type"] for item in reply["input"][-1]["content"]]
        self.assertEqual(kinds, ["input_text", "input_image", "input_file"])
        with self.assertRaises(neon_text.NeonError):
            neon_text.prepare_files([{"mimeType": "image/jpeg", "data": jpeg, "name": "photo.jpg"}], "kie-deepseek")


if __name__ == "__main__":
    unittest.main()
