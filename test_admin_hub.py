import pathlib
import unittest


ROOT = pathlib.Path(__file__).parent


class AdminHubTest(unittest.TestCase):
    def test_hub_is_its_own_page(self):
        hub = (ROOT / "admin_hub.html").read_text(encoding="utf-8")
        server = (ROOT / "main.py").read_text(encoding="utf-8")
        chat = (ROOT / "tilda" / "01-chat-ii.html").read_text(encoding="utf-8")
        self.assertIn('href="/admin"', hub)
        self.assertIn("neirozhiga-ai-telegram-bot-production-7ae5.up.railway.app/admin", hub)
        self.assertIn("Клиенты, кредиты, модели", hub)
        self.assertNotIn("сообщества ВК", hub)
        self.assertIn("vkdonutassistantbot-production.up.railway.app/admin", hub)
        self.assertIn('@app.get("/admins")', server)
        self.assertIn('href="/admins"', (ROOT / "admin_panel.html").read_text(encoding="utf-8"))
        self.assertIn(".nya-model>button,.nya-model>.nya-menu{display:none!important}", chat)


if __name__ == "__main__":
    unittest.main()
