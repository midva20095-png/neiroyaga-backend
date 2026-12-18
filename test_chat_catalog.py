import json
import pathlib
import unittest


PAGE = pathlib.Path(__file__).with_name("tilda") / "01-chat-ii.html"
GOOGLE = {"flash", "pro", "nanobanana", "nanobanana_pro"}
NEED = {"veo-3-1-fast", "suno", "kie-flux", "kling-2-1-master", "giga-lite", "giga-ultra"}


def extra_models():
    text = PAGE.read_text(encoding="utf-8")
    mark = "var EXTRA = "
    start = text.find(mark)
    if start < 0:
        raise AssertionError("в чате нет запасного списка моделей")
    start += len(mark)
    end = text.find(";\n", start)
    return json.loads(text[start:end])


class ChatCatalogTest(unittest.TestCase):
    def test_page_keeps_non_google_models_without_server(self):
        models = extra_models()
        ids = {item["id"] for item in models}
        self.assertTrue(NEED <= ids)
        self.assertTrue(ids.isdisjoint(GOOGLE))
        self.assertGreaterEqual(len(models), 30)
        for item in models:
            self.assertTrue(item.get("id") and item.get("name"))

    def test_menu_uses_the_saved_list_before_the_request(self):
        text = PAGE.read_text(encoding="utf-8")
        self.assertIn("S.vmodels = EXTRA.slice()", text)
        self.assertIn("fetch(API + '/api/video/models'", text)
        self.assertIn("if (remote.length) S.vmodels = remote", text)
        self.assertIn("nya-sh-modes", text)
        self.assertIn("Быстро и дёшево", text)
        self.assertIn("Модели для текста", text)
        self.assertNotIn("['chat', 'Чат'], ['image', 'Картинки'], ['video', 'Видео'], ['audio', 'Музыка']", text)
        self.assertNotIn("req('/api/video/models')", text)

    def test_launch_does_not_ask_permission_first(self):
        text = PAGE.read_text(encoding="utf-8")
        start = text.find("function req(")
        end = text.find("function toast", start)
        body = text[start:end]
        self.assertIn("headers['Content-Type'] = 'text/plain'", body)
        self.assertIn("email=' + encodeURIComponent(S.email)", body)
        self.assertIn("isAud ? 'Размер '", text)
        avatar = next(item for item in extra_models() if item["id"] == "wan-2-2-avatar")
        self.assertEqual([q["id"] for q in avatar["qualities"]], ["480p", "720p"])
        self.assertEqual(avatar["max_audio_sec"], 600)
        self.assertEqual(avatar["max_audio_bytes"], 100 * 1024 * 1024)
        self.assertNotIn("application/json", body)
        self.assertNotIn("Authorization", body)
        self.assertIn("function showPct", text)
        self.assertIn("navigator.share", text)
        self.assertIn("-webkit-touch-callout:default", text)
        self.assertIn(".nya-asp-menu.on,.nya-opt-menu.on{position:fixed", text)
        self.assertIn('class="nya-mcom"', text)
        self.assertIn('class="nya-attach" id="nya-add"', text)
        self.assertEqual(text.count(".nya-add{"), 1)
        self.assertIn(">Вложить<", text)
        self.assertNotIn("Картинки, видео и песни — видны с любого устройства", text)
        self.assertNotIn('title="Смайлы"', text)
        self.assertIn('data-act="profmenu"', text)
        self.assertIn(">Центр управления</a>", text)
        self.assertIn("left:0!important;right:0!important;width:100%!important", text)
        self.assertIn('class="nya-ib nya-mob nya-chats" data-act="chats"', text)
        self.assertIn(">Чаты</span>", text)
        self.assertIn(".nya-roll{flex:0 1 auto;gap:4px}", text)
        self.assertIn(".nya-asp-wrap,.nya-vdur{flex:0 0 auto;max-width:none}", text)
        self.assertIn("chat: cid", text)
        self.assertIn("r.status !== 'lost'", text)
        self.assertNotIn("kie-haiku", text)
        ids = {item["id"] for item in extra_models()}
        self.assertIn("gemini-4-neon", ids)
        self.assertIn("gemini-3.8-flash", ids)
        self.assertIn("gemini-4-argon", ids)
        for gone in ("gemini-4-hydrogen", "gemini-3-6-flash", "gemini-3.1-pro", "gemini-3-pro", "claude-opus-4-6", "claude-opus-4-5"):
            self.assertNotIn(gone, ids)
        flash = next(item for item in extra_models() if item["id"] == "gemini-3.8-flash")
        self.assertTrue(flash["metered"])
        self.assertEqual(flash["min_price"], 0.01)
        luna = next(item for item in extra_models() if item["id"] == "gpt-6-luna")
        self.assertTrue(luna["metered"])
        self.assertEqual(sum(1 for item in extra_models() if item["id"] == "gpt-6-3-astra"), 1)
        self.assertNotIn("gpt-6.3-astra", ids)
        deepseek = next(item for item in extra_models() if item["id"] == "kie-deepseek")
        self.assertTrue(deepseek["metered"])
        self.assertEqual(deepseek["credits"], 5)
        self.assertEqual(deepseek["desc"], "Дешёвый короткий ответ. Без фото.")
        self.assertIn("if (v.metered) return 'от ' + money(v.min_price == null ? 0.01 : v.min_price) + ' кр.';", text)
        self.assertIn("function money(", text)
        server = pathlib.Path(__file__).with_name("main.py").read_text(encoding="utf-8")
        start = server.find("KIE_CHAT_MODELS = {")
        end = server.find("VIDEO_MODELS.update", start)
        self.assertNotIn("haiku", server[start:end].lower())
        self.assertNotIn("kie-deepseek", server[start:end])


if __name__ == "__main__":
    unittest.main()
