"""Собирает блок страницы поддержки и локальный предпросмотр из сохранённой страницы."""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACK = ROOT / "support_pack"
PAGE = pathlib.Path("/tmp/support-page.html")
CSS = (PACK / "kb.css").read_text(encoding="utf-8")
JS = (PACK / "kb-client.js").read_text(encoding="utf-8")
ARCHIVE = (PACK / "archive-client.js").read_text(encoding="utf-8")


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


def support_block(page_html: str) -> str:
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
    old_ack = "add(p.text,'outgoing',p.media);if(p.media)setAttachment(null);"
    new_ack = "add(p.text,'outgoing',p.media);if(window.nyhelpArchiveAck)window.nyhelpArchiveAck(p);if(p.media)setAttachment(null);"
    if old_ack not in block:
        raise SystemExit("подтверждение отправки не найдено")
    block = block.replace(old_ack, new_ack, 1)
    old_close = "if(d==='SYSTEM_CLOSE_DIALOG'){end();return}"
    new_close = "if(d==='SYSTEM_CLOSE_DIALOG'){if(window.nyhelpArchiveClose)window.nyhelpArchiveClose();end();return}"
    if old_close not in block:
        raise SystemExit("закрытие диалога не найдено")
    block = block.replace(old_close, new_close, 1)
    old_in = "add(d,'incoming',!!media(d));play()"
    new_in = "add(d,'incoming',!!media(d));if(window.nyhelpArchiveIncoming)window.nyhelpArchiveIncoming(d,!!media(d));play()"
    if old_in not in block:
        raise SystemExit("входящее сообщение не найдено")
    block = block.replace(old_in, new_in, 1)
    old_online = "state('online','Связь с сервером');dispatch();"
    new_online = "state('online','Связь с сервером');if(window.nyhelpArchiveSync)window.nyhelpArchiveSync();dispatch();"
    if old_online not in block:
        raise SystemExit("повторное подключение не найдено")
    block = block.replace(old_online, new_online, 1)
    old_add = "if(type==='outgoing')$('.quick').hidden=true}"
    new_add = (
        "if(type==='outgoing')$('.quick').hidden=true}"
        "window.nyhelpStampLast=function(id){var m=history[history.length-1];if(!m||!id||m.archiveId)return;m.archiveId=id;put('chat_history',JSON.stringify(history));};"
        "window.nyhelpRestoreMessages=function(items){if(!items||!items.length)return;var used={};items.forEach(function(item){if(!item||!item.client_message_id)return;if(history.some(function(m){return m.archiveId===item.client_message_id;}))return;var text=item.text||'';if(!text)return;var type=item.type==='incoming'?'incoming':'outgoing',slot=-1;history.forEach(function(m,i){if(slot<0&&!used[i]&&!m.archiveId&&m.text===text&&m.type===type)slot=i;});if(slot>=0){history[slot].archiveId=item.client_message_id;used[slot]=1;return;}history.push({text:text,type:type,time:item.time||time(),isMedia:!!item.media,archiveId:item.client_message_id});render(history[history.length-1]);});put('chat_history',JSON.stringify(history));if(history.some(function(m){return m.type==='outgoing';}))$('.quick').hidden=true;};"
    )
    if old_add not in block:
        raise SystemExit("функция add не найдена")
    block = block.replace(old_add, new_add, 1)
    extra = "<style>\n" + CSS + "</style><script>\n" + JS + "\n</script><script>\n" + ARCHIVE + "\n</script>"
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
body{margin:0;background:#090710;color:#f8f3ff}
#nyhelp{--bg:#090710;--panel:#14101f;--line:#342448;--text:#f8f3ff;--mut:#c1b4d2;--gold:#ffdc4c;--violet:#b76bff;--cyan:#6be8ff;position:relative;isolation:isolate;overflow:hidden;background:radial-gradient(ellipse at 12% 4%,#47206b55,transparent 38%),radial-gradient(ellipse at 90% 27%,#71175a30,transparent 35%),var(--bg);color:var(--text);font:400 15px/1.55 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;min-height:100vh;padding:0 24px 34px}
#nyhelp *,#nyhelp *:before,#nyhelp *:after{box-sizing:border-box}
#nyhelp h1,#nyhelp p{margin:0}
#nyhelp button,#nyhelp textarea{font:inherit;color:inherit}
#nyhelp button{cursor:pointer}
#nyhelp .wrap{max-width:860px;margin:auto}
#nyhelp .eyebrow{display:flex;align-items:center;gap:8px;font-size:11px;font-weight:800;letter-spacing:.16em;color:var(--violet);text-transform:uppercase;padding-top:28px}
#nyhelp h1{font-size:clamp(32px,4.7vw,52px);letter-spacing:-.055em;line-height:1.06;margin:9px 0 12px;font-weight:850}
#nyhelp h1 span{color:var(--gold)}
#nyhelp .sub{color:var(--mut);max-width:640px}
#nyhelp .chat{display:flex;flex-direction:column;height:clamp(540px,68dvh,720px);margin-top:22px;overflow:hidden;position:relative;border:1px solid #8950ba80;border-radius:22px;background:linear-gradient(160deg,#1c142c,#100c19 68%);box-shadow:0 0 36px #9d32ff19}
#nyhelp .chat:before{content:"";height:2px;position:absolute;inset:0 0 auto;background:linear-gradient(90deg,transparent,#d554ff,var(--cyan),transparent)}
#nyhelp .chathead{display:flex;align-items:center;gap:12px;padding:18px;border-bottom:1px solid var(--line)}
#nyhelp .avatar{width:54px;height:54px;border-radius:17px;border:1px solid #c77aff;background:radial-gradient(circle at 30% 30%,#b76bff,#3a1760);box-shadow:0 0 16px #a53aff50}
#nyhelp .chatname b{display:block;font-size:17px}
#nyhelp .status{display:flex;align-items:center;gap:6px;color:var(--mut);font-size:12px}
#nyhelp .status i{width:8px;height:8px;border-radius:50%;background:#77edb1;box-shadow:0 0 10px #77edb1}
#nyhelp .log{min-height:0;flex:1;overflow:auto;padding:22px 18px;display:flex;flex-direction:column;gap:15px;background:radial-gradient(ellipse at 10% 20%,#51207b20,transparent 70%)}
#nyhelp .row{display:flex;flex-direction:column;align-items:flex-start;gap:4px}
#nyhelp .row.outgoing{align-items:flex-end}
#nyhelp .bubble{padding:12px 15px;background:#21182f;border:1px solid #3d2b54;border-radius:4px 17px 17px 17px;max-width:90%;white-space:pre-wrap;overflow-wrap:anywhere}
#nyhelp .outgoing .bubble{background:linear-gradient(125deg,#502680,#6a2375);border-color:#9c4fce;border-radius:17px 4px 17px 17px}
#nyhelp .compose{padding:12px 16px 16px;border-top:1px solid var(--line);background:#15101f}
#nyhelp .inputbox{border:1px solid #523768;border-radius:16px;background:#0c0914;padding:9px}
#nyhelp .inputbox:focus-within{border-color:var(--violet);box-shadow:0 0 18px #9d32ff26}
#nyhelp textarea{display:block;width:100%;resize:vertical;min-height:52px;max-height:140px;padding:8px;border:0;outline:0;background:transparent;font-size:16px}
#nyhelp textarea::placeholder{color:#9e8bb4}
#nyhelp .tools{display:flex;align-items:center;gap:8px}
#nyhelp .spacer{flex:1}
#nyhelp .send{appearance:none;display:flex;align-items:center;min-height:44px;border:0;border-radius:12px;padding:9px 15px;background:linear-gradient(110deg,#ffeb89,#ffca34);color:#1c1324;font-weight:850}
#nyhelp .kbopen{appearance:none;min-height:44px;border:1px solid #654384;background:#241634;color:#ffdc4c;border-radius:12px;padding:8px 12px;font-weight:750}
@media(max-width:760px){#nyhelp{padding:0 12px 16px}#nyhelp .eyebrow{padding-top:16px}#nyhelp h1{font-size:32px;margin:6px 0 8px}#nyhelp .chat{height:min(560px,62dvh);margin-top:14px}#nyhelp .chathead{padding:12px}#nyhelp .avatar{width:43px;height:43px}#nyhelp .log{padding:14px 12px}}
@media(prefers-reduced-motion:reduce){#nyhelp *,#nyhelp *:before,#nyhelp *:after{animation:none!important}}
</style>
</head>
<body>
<section id="nyhelp" data-demo="1" data-state="online" lang="ru" aria-labelledby="nyhelp-title">
<div class="wrap">
<div class="eyebrow">Центр помощи</div>
<h1 id="nyhelp-title">Чем можем <span>помочь?</span></h1>
<p class="sub">Демонстрационный экран. Сообщения оператору не отправляются.</p>
<div class="chat">
<div class="chathead"><div class="avatar" aria-hidden="true"></div><div class="chatname"><b>Чат поддержки</b><div class="status"><i></i>Демонстрация справки</div></div></div>
<div class="log" role="log" aria-label="Справка"></div>
<div class="compose">
<div class="inputbox">
<textarea maxlength="3000" aria-label="Вопрос в справку" placeholder="Напишите вопрос или выберите тему"></textarea>
<div class="draft" hidden></div>
<div class="tools"><button type="button" class="kbopen" hidden>Справка</button><span class="spacer"></span><button type="button" class="send">Отправить</button></div>
</div>
</div>
</div>
</div>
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
  var bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = text;
  row.appendChild(bubble);
  document.querySelector("#nyhelp .log").appendChild(row);
  document.querySelector("#nyhelp textarea").value = "";
});
</script>
</body>
</html>
"""


def main():
    page = PAGE.read_text(encoding="utf-8", errors="replace")
    block = support_block(page)
    out = ROOT / "pages" / "04-podderzhka.html"
    out.write_text("<!-- НейроЯга · только блок страницы поддержки. Шапка и остальные страницы не входят в этот файл. -->\n" + block, encoding="utf-8")
    (PACK / "preview.html").write_text(preview(catalog()), encoding="utf-8")
    print("pages", out.stat().st_size, "preview", (PACK / "preview.html").stat().st_size)


if __name__ == "__main__":
    main()
