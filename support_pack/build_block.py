"""Собирает блок Тильды и локальный предпросмотр из сохранённой страницы поддержки."""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACK = ROOT / "support_pack"
PAGE = pathlib.Path("/tmp/support-page.html")
CSS = (PACK / "kb.css").read_text(encoding="utf-8")
JS = (PACK / "kb-client.js").read_text(encoding="utf-8")


def catalog():
    raw = json.loads((PACK / "knowledge.json").read_text(encoding="utf-8"))
    titles = {a["id"]: a["title"] for a in raw["articles"]}
    articles = []
    for article in raw["articles"]:
        steps = []
        for index, step in enumerate(article.get("steps") or [], start=1):
            item = {"n": index, "text": step.get("text") or "", "alt": step.get("alt") or ""}
            image = step.get("image") or ""
            if image:
                item["image"] = image
                item["asset"] = image.rsplit("/", 1)[-1]
            steps.append(item)
        articles.append({
            "id": article["id"],
            "category": article["category"],
            "title": article["title"],
            "url": article.get("url") or "",
            "note": article.get("note") or "",
            "keywords": article.get("keywords") or [],
            "steps": steps,
            "related": [{"id": rel, "title": titles.get(rel, rel)} for rel in article.get("related") or []],
        })
    return {"categories": raw["categories"], "articles": articles}


def tilda_block(page_html: str) -> str:
    start = page_html.find('<section id="nyhelp"')
    end = page_html.find("</script></section>", start)
    if start < 0 or end < 0:
        raise SystemExit("блок поддержки на странице не найден")
    block = page_html[start:end + len("</script></section>")]
    block = block.replace(
        '<section id="nyhelp" lang="ru"',
        '<section id="nyhelp" lang="ru" data-api="https://neiroyaga-backend-production.up.railway.app"',
        1,
    )
    old_btn = '<button type="button" class="ib attach"'
    new_btn = '<button type="button" class="kbopen" hidden aria-label="Справка">Справка</button><button type="button" class="ib attach"'
    if old_btn not in block:
        raise SystemExit("кнопка вложения не найдена")
    block = block.replace(old_btn, new_btn, 1)
    old_submit = "function submit(){if(send.disabled)return;"
    new_submit = "function submit(){if(window.nyhelpKbIntercept&&window.nyhelpKbIntercept())return;if(send.disabled)return;"
    if old_submit not in block:
        raise SystemExit("submit не найден")
    block = block.replace(old_submit, new_submit, 1)
    old_hist = "function renderHistory(){$('.historynav').hidden=true;"
    new_hist = "function renderHistory(){if(window.nyhelpKbDetach)window.nyhelpKbDetach();$('.historynav').hidden=true;"
    if old_hist not in block:
        raise SystemExit("renderHistory не найден")
    block = block.replace(old_hist, new_hist, 1)
    old_end = "requestAnimationFrame(bottom);$('.quick').hidden=history.some(function(m){return m.type==='outgoing'})}"
    new_end = "requestAnimationFrame(bottom);$('.quick').hidden=history.some(function(m){return m.type==='outgoing'});if(window.nyhelpKbRefresh)window.nyhelpKbRefresh()}"
    if old_end not in block:
        raise SystemExit("конец renderHistory не найден")
    block = block.replace(old_end, new_end, 1)
    extra = "<style>\n" + CSS + "</style><script>\n" + JS + "\n</script>"
    needle = "</script></section>"
    if needle not in block:
        raise SystemExit("конец блока не найден")
    return block.replace(needle, "</script>" + extra + "</section>", 1)


def preview(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>НейроЯга AI — предпросмотр справки поддержки</title>
<link rel="stylesheet" href="kb.css">
<style>
body{margin:0;background:#090710;color:#f8f3ff;font:16px/1.45 system-ui,sans-serif}
#nyhelp{max-width:720px;margin:0 auto;padding:16px}
#nyhelp .log{display:flex;flex-direction:column;gap:12px;min-height:240px}
#nyhelp textarea{width:100%;min-height:52px;margin-top:12px;border-radius:12px;border:1px solid #523768;background:#0c0914;color:#f8f3ff;padding:8px;font:inherit}
#nyhelp .send{min-height:44px;margin-top:8px;border:0;border-radius:12px;padding:8px 14px;background:linear-gradient(110deg,#ffeb89,#ffca34);color:#1c1324;font-weight:800}
.demoflag{color:#ffdc4c;font-size:12px;letter-spacing:.08em;text-transform:uppercase}
</style>
</head>
<body>
<p class="demoflag">Демонстрация · сообщения оператору не отправляются</p>
<section id="nyhelp" data-demo="1" lang="ru" aria-label="Справка поддержки">
<div class="log" role="log" aria-label="Справка"></div>
<div class="draft" hidden></div>
<textarea maxlength="3000" aria-label="Вопрос в справку" placeholder="Напишите вопрос или выберите тему"></textarea>
<button type="button" class="send">Отправить</button>
<button type="button" class="kbopen" hidden>Справка</button>
</section>
<script type="application/json" id="nyhelp-kb-data">""" + payload + """</script>
<script src="kb-client.js"></script>
<script>
document.querySelector("#nyhelp .send").addEventListener("click", function () {
  if (window.nyhelpKbIntercept && window.nyhelpKbIntercept()) return;
  var text = document.querySelector("#nyhelp textarea").value.trim();
  if (!text) return;
  var row = document.createElement("div");
  row.className = "row outgoing";
  row.textContent = text;
  document.querySelector("#nyhelp .log").appendChild(row);
  document.querySelector("#nyhelp textarea").value = "";
});
</script>
</body>
</html>
"""


def main():
    page = PAGE.read_text(encoding="utf-8", errors="replace")
    block = tilda_block(page)
    out = ROOT / "tilda" / "04-podderzhka.html"
    out.write_text("<!-- НейроЯга · только блок страницы поддержки. Шапка и остальные страницы не входят в этот файл. -->\n" + block, encoding="utf-8")
    (PACK / "preview.html").write_text(preview(catalog()), encoding="utf-8")
    print("tilda", out.stat().st_size, "preview", (PACK / "preview.html").stat().st_size)


if __name__ == "__main__":
    main()
