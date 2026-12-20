"""Offline browser smoke tests using fixture API responses; no live site access."""
import os
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote
import pytest
pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright, expect

HTML=Path("admin_panel.html").read_text(encoding="utf-8")
ORIGIN="http://admin.test"
NOW="2026-12-13T12:00:00Z"
STATS={"ok":True,"users":{"credits":100,"total":1,"active7":1},"vip":0,"storage":0,"payments":[],"bot":True,"receipts":False,"support_online":0}
ANALYTICS={"ok":True,"revenue":50,"payments":1,"average":50,"registrations":1,"active":{"day":1,"week":1,"month":1},"generators":1,"toGeneration":100,"toPayment":100,"repeatBuyers":0,"repeatShare":0,"errorRate":0,"chart":[{"label":"13.12","revenue":50,"regs":1,"gens":1}]}


def client_fixture(email):
    return {"ok":True,"email":email,"credits":100,"paid":0,"works":0,"invited":0,"created":"13.12.2026","payments":[],"history":[]}


def fixture(route,role):
    path=urlsplit(route.request.url).path
    if path=="/admin/app/":
        return route.fulfill(status=200,content_type="text/html; charset=utf-8",body=HTML)
    if path=="/api/admin/users":
        query=parse_qs(urlsplit(route.request.url).query)
        blocked=query.get("blocked")==["1"]
        page=int(query.get("page",["1"])[0])
        users=[{"email":"first@example.test","nick":"First","credits":10},{"email":"second@example.test","nick":"Second","credits":20}]
        if blocked:
            users=[{"email":f"blocked{i}@example.test","blocked":True} for i in (range(1,51) if page==1 else [51])]
        return route.fulfill(status=200,json={"ok":True,"users":users,"page":page,"limit":50,"total":51 if blocked else 2})
    if path.startswith("/api/admin/user/"):
        return route.fulfill(status=200,json=client_fixture(unquote(path.rsplit("/",1)[1])))
    data={
        "/api/admin/crm/followups":{"ok":True,"items":[]},
        "/api/admin/crm":{"ok":True,"profile":{"stage":"new","notes":"","follow_up":"","version":0,"updated_at":None},"stats":{"spend_ops":0,"spent":0,"refunded":0,"admin_delta":0,"payments":0,"last_payment":None}},
        "/api/admin/me":{"ok":True,"role":role,"actor":"owner" if role=="owner" else "test-employee"},
        "/api/admin/stats":STATS,
        "/api/admin/analytics":ANALYTICS,
        "/api/admin/alerts":{"ok":True,"unread":3,"items":[{"id":1,"client_id":"acc_ci","kind":"text","at":NOW,"seen":False}]},
        "/api/admin/support/live-history":{"ok":True,"client_id":"acc_ci","more":False,"items":[{"id":1,"role":"user","text":"Test support message","attachment":False,"at":NOW}]},
        "/api/admin/push/devices":{"ok":True,"items":[]},
        "/api/admin/system-status":{"ok":True,"backend":True,"database":True,"database_migrated":True,"telegram_configured":True,"support_connections":0,"admin_alerts_available":True,"checked_at":NOW},
        "/api/admin/push/status":{"ok":True,"devices":1,"unread":3,"queued":2,"attempted":1,"key_ready":True,"oldest":NOW},
        "/api/admin/dialogs":{"ok":True,"page":1,"limit":30,"total":1,"items":[{"client_id":"acc_ci","email":"ci@example.test","stage":"open","online":True,"at":NOW,"preview":"Test support message"}]},
        "/api/admin/dialogs/detail":{"ok":True,"client_id":"acc_ci","online":True,"stage":"open","version":0,"reported_place":"","note":"","presence":{"enhanced":True,"typing":True,"timezone":"Europe/Moscow","language":"ru-RU"},"rating":{"score":5,"at":NOW},"geo":{"country":"Россия","city":"Москва","country_code":"RU","at":NOW,"source":"db-ip"},"profile":{"email":"ci@example.test","nick":"CI customer","credits":10,"paid":50,"registered":NOW,"last_login":NOW},"more":False,"items":[{"id":1,"role":"user","text":"Test support message","at":NOW}]},
        "/api/admin/dialogs/read":{"ok":True},
        "/api/admin/dialogs/search":{"ok":True,"more":False,"items":[{"id":1,"client_id":"acc_ci","email":"ci@example.test","text":"Test support message","role":"user","at":NOW}]},
        "/api/admin/dialogs/metrics":{"ok":True,"overview":{"opened":1,"resolved":0,"unassigned":1,"urgent":0},"totals":{"incoming":1,"outgoing":1,"active_dialogs":1},"feedback":{"count":1,"average":5.0},"operators":[{"actor":"owner","replies":1,"dialogs":1,"uncertain":0}]},
        "/api/admin/dialogs/operators":{"ok":True,"items":[{"login":"owner","name":"Владелец"}]},
        "/api/admin/dialogs/replies":{"ok":True,"items":[{"id":1,"title":"Тестовый ответ","body":"Спасибо!"}]},
        "/api/admin/dialogs/send":{"ok":True,"id":2,"state":"socket"},
        "/api/admin/dialogs/workflow":{"ok":True,"version":1},
        "/api/admin/dialogs/history":{"ok":True,"more":False,"items":[{"id":1,"role":"user","text":"Previous chat","at":NOW}]},
        "/api/admin/support/cases":{"ok":True,"total":0,"page":1,"limit":30,"items":[]},
        "/api/admin/payments":{"ok":True,"total":0,"page":1,"limit":50,"items":[],"rub":0,"credits":0},
        "/api/admin/expenses":{"ok":True,"total":0,"page":1,"limit":50,"items":[],"income_rub":0,"expense_rub":0,"recorded_difference_rub":0,"payment_count":0,"expense_count":0},
        "/api/admin/forum":{"ok":True,"posts":[],"comments":[],"posts_more":False,"comments_more":False},
        "/api/admin/hall":{"ok":True,"messages":[],"bans":[],"more":False},
        "/api/admin/sessions":{"ok":True,"items":[]},
        "/api/admin/audit":{"ok":True,"items":[],"more":False},
        "/api/admin/staff":{"ok":True,"items":[]},
        "/api/admin/logout":{"ok":True}
    }.get(path)
    if data is None:
        return route.fulfill(status=404,body="not found")
    return route.fulfill(status=200,json=data)


def open_page(browser,role,width,height):
    context=browser.new_context(viewport={"width":width,"height":height},service_workers="block",accept_downloads=True)
    page=context.new_page()
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    page.route("**/*",lambda route:fixture(route,role) if route.request.url.startswith(ORIGIN+"/") else route.abort())
    page.add_init_script("sessionStorage.setItem('ny_admin','offline-test-token')")
    page.goto(ORIGIN+"/admin/app/")
    expect(page.locator("#adminnav")).to_be_attached()
    return context,page,errors


def select(page,tab,width):
    if width<768:
        page.locator("#navtoggle").click()
        expect(page.locator("#adminnav")).to_be_visible()
    page.locator('[data-t="'+tab+'"]').click()


def no_horizontal_overflow(page,width):
    actual=page.evaluate("Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)")
    assert actual<=width+2,(width,actual)


def assert_fixed_shell(page,width,height):
    assert page.evaluate("getComputedStyle(document.body).overflowY==='hidden'"),(width,height)
    assert page.evaluate("document.documentElement.scrollHeight<=innerHeight+2"),(width,height)
    box=page.locator("#view").bounding_box()
    assert box and box["y"]>=0 and box["y"]+box["height"]<=height+2,(width,height,box)


def assert_workspace(page,width,height):
    assert_fixed_shell(page,width,height)
    no_horizontal_overflow(page,width)
    assert page.evaluate("document.documentElement.scrollHeight<=innerHeight+2"),(width,height)
    assert page.locator("#view").evaluate("(e)=>e.scrollTop===0 && e.scrollHeight<=e.clientHeight+2"),(width,height)
    for selector in ("#dialogShell","#dialogMessages","#dialogSend"):
        box=page.locator(selector).bounding_box()
        assert box and box["y"]>=0 and box["y"]+box["height"]<=height+2,(selector,width,height,box)
    assert page.locator("#dialogMessages").bounding_box()["height"]>=60,(width,height)

def run(browser):
    for width,height in [(320,640),(390,844),(768,1024),(1280,720),(1440,900),(1536,830)]:
        context,page,errors=open_page(browser,"owner",width,height)
        expect(page.locator("#reportExport")).to_be_visible()
        expect(page.locator("#topUnread")).to_have_text("3")
        assert_fixed_shell(page,width,height)
        page.locator("#view").evaluate("(e)=>e.scrollTop=e.scrollHeight")
        no_horizontal_overflow(page,width)
        select(page,"support",width)
        expect(page.locator("[data-live-client]")).to_be_visible()
        page.locator("[data-live-client]").click()
        expect(page.locator("#dialogMessages")).to_contain_text("Test support message")
        expect(page.locator("#dialogClientInfo")).to_contain_text("ci@example.test")
        expect(page.locator("#dialogTyping")).to_be_visible()
        assert_workspace(page,width,height)
        page.locator("#dialogCardJump").click()
        expect(page.locator("#dialogContext")).to_contain_text("Europe/Moscow")
        expect(page.locator("#dialogGeo")).to_contain_text("Россия, Москва")
        expect(page.locator("#dialogGeoSource")).to_have_attribute("href","https://db-ip.com")
        expect(page.locator("#dialogClientInfo")).to_contain_text("5 / 5")
        page.locator('[data-profile-tab="history"]').click()
        page.locator("#dialogHistory").click()
        expect(page.locator("#dialogOldHistory")).to_contain_text("Previous chat")
        page.locator('[data-profile-tab="finance"]').click()
        expect(page.locator("#dialogFinance")).to_contain_text("50")
        page.locator('[data-profile-tab="support"]').click()
        page.locator("#dialogPriority").select_option("urgent")
        page.locator("#dialogAssignee").select_option("owner")
        page.locator("#dialogSave").click()
        expect(page.locator("#dialogSaveState")).to_have_text("Сохранено")
        page.locator("#dialogProfileHide").click()
        assert_workspace(page,width,height)
        composer_before=page.locator("#dialogSend").bounding_box()
        page.locator("#dialogQuick").click()
        assert_workspace(page,width,height)
        composer_after=page.locator("#dialogSend").bounding_box()
        assert abs(composer_before["y"]-composer_after["y"])<2,(width,composer_before,composer_after)
        page.locator("[data-quick=\"7\"]").click()
        expect(page.locator("#dialogText")).to_have_value("Спасибо!")
        page.locator("#dialogText").fill("")
        page.locator("#dialogEmoji").click()
        page.locator("#emojiQuery").fill("оплата")
        expect(page.locator('[data-emoji="💳"]')).to_be_visible()
        page.locator('[data-emoji-fav="💳"]').click()
        page.locator('[data-emoji="💳"]').click()
        expect(page.locator("#dialogText")).to_have_value("💳")
        page.locator('[data-emoji-tab="Избранные"]').click()
        expect(page.locator('[data-emoji="💳"]')).to_be_visible()
        page.locator('[data-emoji-tab="Недавние"]').click()
        expect(page.locator('[data-emoji="💳"]')).to_be_visible()
        page.locator('[data-emoji-tab="Частые"]').click()
        expect(page.locator('[data-emoji="💳"]')).to_be_visible()
        page.locator("#emojiClose").click()
        page.locator("#dialogText").fill("Hello client")
        with page.expect_request(lambda r:"/api/admin/dialogs/send" in r.url and r.method=="POST") as send:
            page.locator("#dialogSend").click()
        assert send.value.post_data_json["body"]=="Hello client"
        expect(page.locator("#dialogSendState")).to_contain_text("Передано")
        page.locator("#dialogAppearance").click()
        page.locator("[data-theme-choice=forest]").click()
        page.locator("[data-wall-choice=aurora]").click()
        expect(page.locator("#dialogShell")).to_have_attribute("data-wall","aurora")
        page.locator("[data-pref=motion]").select_option("off")
        expect(page.locator("#dialogShell")).to_have_attribute("data-motion","off")
        assert page.locator(".dialog-wall-layer").evaluate("(e)=>getComputedStyle(e).animationName")=="none"
        page.locator("[data-pref=motion]").select_option("premium")
        page.emulate_media(reduced_motion="reduce")
        expect(page.locator("#dialogShell")).to_have_attribute("data-motion","off")
        page.emulate_media(reduced_motion="no-preference")
        page.locator("[data-pref=density]").select_option("compact")
        expect(page.locator("#dialogShell")).to_have_attribute("data-density","compact")
        page.locator("[data-wall-choice=grid]").click()
        expect(page.locator("#dialogShell")).to_have_attribute("data-theme","forest")
        expect(page.locator("#dialogShell")).to_have_attribute("data-wall","grid")
        page.locator("#dialogExtraClose").click()
        page.locator("#dialogAppearance").click()
        expect(page.locator("[data-wall-choice=grid]")).to_have_attribute("aria-pressed","true")
        expect(page.locator("[data-pref=density]")).to_have_value("compact")
        page.locator("#dialogExtraClose").click()
        page.locator("#dialogGlobalSearch").click()
        page.locator("#dialogSearchText").fill("support")
        page.locator("#dialogSearchRun").click()
        expect(page.locator("#dialogSearchResults")).to_contain_text("Test support message")
        page.locator("#dialogExtraClose").click()
        page.locator("#dialogMetrics").click()
        expect(page.locator("#dialogMetricResult")).to_contain_text("Входящие за период")
        expect(page.locator("#dialogMetricResult")).to_contain_text("5.0/5")
        page.locator("#dialogExtraClose").click()
        assert_workspace(page,width,height)
        if width<768:
            page.locator("#dialogPaneInbox").click()
            expect(page.locator("#dialogList")).to_be_visible()
            expect(page.locator("#dialogMessages")).to_be_hidden()
            page.locator("#dialogPaneChat").click()
            assert_workspace(page,width,height)
        select(page,"system",width)
        expect(page.locator("#sysResult")).to_contain_text("Push: заданий в очереди")
        assert_fixed_shell(page,width,height)
        no_horizontal_overflow(page,width)
        select(page,"security",width)
        expect(page.locator("#staffCreate")).to_be_visible()
        assert_fixed_shell(page,width,height)
        no_horizontal_overflow(page,width)
        page.locator("#logout").click()
        expect(page.locator("#getcode")).to_be_visible()
        assert not errors,errors
        context.close()
    for role,expected in [("support",["dialogs","cases"]),("moderator",["ban"]),("finance",["finance","expenses","costs"])]:
        context,page,errors=open_page(browser,role,390,844)
        expect(page.locator('[data-t]')).to_have_count(len(expected))
        assert page.locator('[data-t]').evaluate_all("(els)=>els.map(e=>e.dataset.t)")==expected
        expect(page.locator("#quickSupport")).to_be_hidden()
        if role=="finance":
            select(page,"expenses",390)
            expect(page.locator("#expenseSave")).to_be_hidden()
        if role=="moderator":
            expect(page.locator('[data-t="ban"]')).to_be_visible()
        no_horizontal_overflow(page,390)
        assert not errors,errors
        context.close()
    context,page,errors=open_page(browser,"owner",1440,900)
    with page.expect_download() as download:
        page.locator("#reportExport").click()
    assert download.value.suggested_filename=="neiroyaga-summary-30.csv"
    assert not errors,errors
    # Hold the first client's response, open the second, then release the first.
    # A delayed reply must not replace the currently selected client.
    held=[]
    page.route("**/api/admin/user/first%40example.test",lambda route:held.append(route))
    select(page,"users",1440)
    page.locator('[data-u="first@example.test"]').click()
    select(page,"users",1440)
    page.locator('[data-u="second@example.test"]').click()
    expect(page.locator("#crmProfile")).to_be_visible()
    expect(page.locator("#view")).to_contain_text("second@example.test")
    assert len(held)==1
    held.pop().fulfill(status=200,json=client_fixture("first@example.test"))
    page.wait_for_timeout(200)
    expect(page.locator("#view")).to_contain_text("second@example.test")
    expect(page.locator("#view")).not_to_contain_text("first@example.test")
    # Hold a password-reset response, then switch to another client's card.
    page.route("**/api/admin/password",lambda route:held.append(route))
    page.once("dialog",lambda dialog:dialog.accept())
    page.locator("#pw").click()
    select(page,"users",1440)
    page.locator('[data-u="first@example.test"]').click()
    # The first route has already been exercised; release this new request too.
    for _ in range(30):
        if len(held)==2:
            break
        page.wait_for_timeout(20)
    assert len(held)==2
    held.pop().fulfill(status=200,json=client_fixture("first@example.test"))
    expect(page.locator("#pwbox")).to_be_attached()
    held.pop().fulfill(status=200,json={"ok":True,"password":"CI-ONLY-PASSWORD"})
    page.wait_for_timeout(200)
    expect(page.locator("#pwbox")).not_to_contain_text("CI-ONLY-PASSWORD")
    # Blacklist pagination must expose entries beyond the first 50.
    select(page,"ban",1440)
    expect(page.locator("#banbox")).to_contain_text("blocked50@example.test")
    page.locator("#pgNext").click()
    expect(page.locator("#banbox")).to_contain_text("blocked51@example.test")
    assert not errors,errors
    context.close()


def support_protocol(browser):
    # Exercise actual client HTML on a fake transport; no production traffic.
    origin="https://support.test"
    html=Path("pages/04-podderzhka.html").read_text(encoding="utf-8").replace("neiroyaga-backend-production.up.railway.app","support.test")
    context=browser.new_context(viewport={"width":390,"height":844},service_workers="block")
    page=context.new_page()
    sent=[]
    def route_handler(route):
        path=urlsplit(route.request.url).path
        if path=="/support":
            return route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html)
        if path=="/api/support/operator-rating":
            sent.append(route.request.post_data_json)
            return route.fulfill(status=200,json={"ok":True})
        return route.fulfill(status=403,json={"off":True})
    page.route("**/*",route_handler)
    page.add_init_script("""window.__sockets=[]; window.__sent=[];
        window.WebSocket=class {constructor(url){this.url=url;this.readyState=1;window.__sockets.push(this);}
        send(v){window.__sent.push(v);}
        close(){this.readyState=3;if(this.onclose)this.onclose({});}
        emit(v){if(this.onmessage)this.onmessage({data:v});}};""")
    page.goto(origin+"/support")
    page.wait_for_function("window.__sockets.length>0")
    page.evaluate("window.__sockets[0].emit('SYSTEM_CONNECTED')")
    page.locator("#nyhelp textarea").fill("unsent secret draft")
    assert page.evaluate("window.__sent.length")==0
    page.evaluate("window.__sockets[0].emit('SYSTEM_OP_READY:1')")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_HELLO:1')")
    page.locator("#nyhelp textarea").fill("new private draft")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_TYPING:1')")
    assert not any("draft" in x for x in page.evaluate("window.__sent"))
    page.evaluate("""window.__sockets[0].emit('SYSTEM_OP_MESSAGE:'+JSON.stringify({id:17,nonce:'abcde1234567890ABCDE12345',body:'Operator response'}))""")
    expect(page.locator("#nyhelp .log")).to_contain_text("Operator response")
    page.locator("#nyhelp .log .incoming").last.scroll_into_view_if_needed()
    page.evaluate("document.querySelector('#nyhelp .log').dispatchEvent(new Event('scroll'))")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_READ:17:abcde1234567890ABCDE12345')")
    page.evaluate("window.__sockets[0].emit('SYSTEM_OP_RATE:'+'A'.repeat(43));window.__sockets[0].emit('SYSTEM_CLOSE_DIALOG')")
    expect(page.locator("#nyhelp .ny-op-rating")).to_be_visible()
    page.locator('#nyhelp [aria-label="Оценка 5 из 5"]').click()
    expect(page.locator("#nyhelp .ny-op-rating")).to_contain_text("Спасибо за оценку")
    assert sent==[{"token":"A"*43,"score":5}],sent
    context.close()


def account_support_protocol(browser):
    origin="https://support.test"
    cid="acc_s"+"a"*20
    html=Path("pages/04-podderzhka.html").read_text(encoding="utf-8").replace("neiroyaga-backend-production.up.railway.app","support.test")
    context=browser.new_context(viewport={"width":390,"height":844},service_workers="block")
    page=context.new_page()
    def route_handler(route):
        path=urlsplit(route.request.url).path
        if path=="/support":
            return route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html)
        if path=="/api/support/operator-identity":
            assert route.request.headers.get("authorization")=="Bearer ci-site-token"
            return route.fulfill(status=200,json={"ok":True,"client_id":cid})
        return route.fulfill(status=404,json={"off":True})
    page.route("**/*",route_handler)
    page.add_init_script("""localStorage.setItem('nyt_token','ci-site-token');
        localStorage.setItem('chat_client_id','user_test1');
        localStorage.setItem('chat_history',JSON.stringify([{type:'outgoing',text:'Guest-only message'}]));
        localStorage.setItem('chat_history:acc_saaaaaaaaaaaaaaaaaaaa',JSON.stringify([{type:'incoming',text:'Account-only message'}]));
        window.__sockets=[];window.__sent=[];
        window.WebSocket=class {constructor(url){this.url=url;this.readyState=1;window.__sockets.push(this);queueMicrotask(()=>{if(this.onopen)this.onopen({});});}
        send(v){window.__sent.push(v);}
        close(){this.readyState=3;if(this.onclose)this.onclose({});}
        emit(v){if(this.onmessage)this.onmessage({data:v});}};""")
    page.goto(origin+"/support")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_AUTH:ci-site-token')")
    assert page.evaluate("window.__sockets[0].url").endswith("/"+cid+"?op=1&auth=frame")
    assert "ci-site-token" not in page.evaluate("window.__sockets[0].url")
    expect(page.locator("#nyhelp .log")).to_contain_text("Account-only message")
    expect(page.locator("#nyhelp .log")).not_to_contain_text("Guest-only message")
    page.evaluate("window.__sockets[0].emit('SYSTEM_CONNECTED')")
    page.locator("#nyhelp textarea").fill("New account question")
    page.locator("#nyhelp .send").click()
    page.wait_for_function("window.__sent.includes('New account question')")
    page.evaluate("window.__sockets[0].emit('SYSTEM_ACK:New account question'.slice(0,31))")
    expect(page.locator("#nyhelp .log")).to_contain_text("New account question")
    assert "New account question" not in page.evaluate("localStorage.getItem('chat_history')")
    assert "New account question" in page.evaluate("localStorage.getItem('chat_history:acc_saaaaaaaaaaaaaaaaaaaa')")
    context.close()


def support_center_html():
    return Path("pages/05-centr-podderzhki.html").read_text(encoding="utf-8").replace("neiroyaga-backend-production.up.railway.app","support.test")


def install_support_socket(page):
    page.add_init_script("""window.__sockets=[];window.__sent=[];
        window.WebSocket=class {constructor(url){this.url=url;this.readyState=1;window.__sockets.push(this);queueMicrotask(()=>{if(this.onopen)this.onopen({});});}
        send(v){window.__sent.push(v);}
        close(){this.readyState=3;if(this.onclose)this.onclose({});}
        emit(v){if(this.onmessage)this.onmessage({data:v});}};""")


def exchange_support_dialog(page, rating):
    page.get_by_role("button", name="Связаться с оператором").click()
    expect(page.locator("#nyhelp textarea")).to_be_visible()
    sock="window.__sockets.find(s=>s.url.includes('/support/ws/'))"
    page.evaluate(sock+".emit('SYSTEM_CONNECTED')")
    page.locator("#nyhelp textarea").fill("unsent secret draft")
    assert not any("unsent secret draft" in x for x in page.evaluate("window.__sent"))
    page.evaluate(sock+".emit('SYSTEM_OP_READY:1')")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_HELLO:1')")
    page.locator("#nyhelp textarea").fill("new private draft")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_TYPING:1')")
    assert not any(x=="new private draft" for x in page.evaluate("window.__sent"))
    page.locator("#nyhelp .send").click()
    page.wait_for_function("window.__sent.includes('new private draft')")
    page.evaluate(sock+".emit('SYSTEM_ACK:'+'new private draft')")
    expect(page.locator("#nyhelp .log")).to_contain_text("new private draft")
    page.evaluate(sock+".emit('SYSTEM_OP_MESSAGE:'+JSON.stringify({id:17,nonce:'abcde1234567890ABCDE12345',body:'Operator response'}))")
    expect(page.locator("#nyhelp .log")).to_contain_text("Operator response")
    page.locator("#nyhelp .log .incoming").last.scroll_into_view_if_needed()
    page.evaluate("document.querySelector('#nyhelp .log').dispatchEvent(new Event('scroll'))")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_READ:17:abcde1234567890ABCDE12345')")
    page.evaluate(sock+".emit('SYSTEM_OP_RATE:'+'A'.repeat(43));"+sock+".emit('SYSTEM_CLOSE_DIALOG')")
    expect(page.locator("#nyhelp .ny-op-rating")).to_be_visible()
    page.locator('#nyhelp [aria-label="Оценка 5 из 5"]').click()
    expect(page.locator("#nyhelp .ny-op-rating")).to_contain_text("Спасибо за оценку")
    assert rating==[{"token":"A"*43,"score":5}],rating


def support_v2_account_protocol(browser):
    origin="https://support.test"
    cid="acc_s"+"a"*20
    html=support_center_html()
    context=browser.new_context(viewport={"width":1280,"height":800},service_workers="block")
    page=context.new_page()
    calls=[]
    rating=[]
    def route_handler(route):
        path=urlsplit(route.request.url).path
        calls.append(path)
        if path=="/support":
            return route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html)
        if path=="/api/support/operator-identity":
            assert route.request.headers.get("authorization")=="Bearer ci-site-token"
            return route.fulfill(status=200,json={"ok":True,"client_id":cid})
        if path=="/api/support/operator-rating":
            rating.append(route.request.post_data_json)
            return route.fulfill(status=200,json={"ok":True})
        if path=="/api/support/v2/account-case":
            return route.fulfill(status=500,json={"ok":False})
        return route.fulfill(status=404,json={"off":True})
    page.route("**/*",route_handler)
    install_support_socket(page)
    page.add_init_script("""localStorage.setItem('nyt_token','ci-site-token');
        localStorage.setItem('chat_client_id','user_test1');
        localStorage.setItem('chat_history',JSON.stringify([{type:'outgoing',text:'Guest-only message'}]));
        localStorage.setItem('chat_history:acc_saaaaaaaaaaaaaaaaaaaa',JSON.stringify([{type:'incoming',text:'Account-only message'}]));
        localStorage.setItem('nyhelp-v2',JSON.stringify({account:false,caseId:'guest-case',sessionId:'sess',secret:'secret'}));""")
    page.goto(origin+"/support")
    page.wait_for_function("window.__sent.includes('SYSTEM_OP_AUTH:ci-site-token')")
    urls=page.evaluate("window.__sockets.map(s=>s.url)")
    assert any(u.endswith("/"+cid+"?op=1&auth=frame") for u in urls), urls
    assert all("ci-site-token" not in u for u in urls)
    assert not any("/user_" in u for u in urls), urls
    expect(page.locator("#nyhelp .log")).to_contain_text("Account-only message")
    expect(page.locator("#nyhelp .log")).not_to_contain_text("Guest-only message")
    exchange_support_dialog(page, rating)
    assert "new private draft" not in page.evaluate("localStorage.getItem('chat_history')")
    assert "new private draft" in page.evaluate("localStorage.getItem('chat_history:acc_saaaaaaaaaaaaaaaaaaaa')")
    assert "Account-only message" in page.evaluate("localStorage.getItem('chat_history:acc_saaaaaaaaaaaaaaaaaaaa')")
    assert "/api/support/v2/guest-session" not in calls
    assert "/api/support/v2/account-case" in calls
    context.close()


def support_v2_keeps_guest_and_blocks_bad_token(browser):
    origin="https://support.test"
    html=support_center_html()
    context=browser.new_context(viewport={"width":1280,"height":800},service_workers="block")
    page=context.new_page()
    rating=[]
    def route_handler(route):
        path=urlsplit(route.request.url).path
        if path=="/support":
            return route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html)
        if path=="/api/support/operator-rating":
            rating.append(route.request.post_data_json)
            return route.fulfill(status=200,json={"ok":True})
        return route.fulfill(status=404,json={"off":True})
    page.route("**/*",route_handler)
    install_support_socket(page)
    page.add_init_script("localStorage.setItem('chat_client_id','user_test1');")
    page.goto(origin+"/support")
    page.wait_for_function("window.__sockets.some(s=>s.url.endsWith('/user_test1?op=1'))")
    chat=[u for u in page.evaluate("window.__sockets.map(s=>s.url)") if "/support/ws/" in u]
    assert chat==[origin.replace("https","wss")+"/support/ws/user_test1?op=1"], chat
    exchange_support_dialog(page, rating)
    assert "new private draft" in page.evaluate("localStorage.getItem('chat_history')")
    context.close()
    context=browser.new_context(viewport={"width":1280,"height":800},service_workers="block")
    page=context.new_page()
    calls=[]
    def denied(route):
        path=urlsplit(route.request.url).path
        calls.append(path)
        if path=="/support":
            return route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html)
        if path=="/api/support/operator-identity":
            return route.fulfill(status=401,json={"ok":False})
        return route.fulfill(status=404,json={"off":True})
    page.route("**/*",denied)
    install_support_socket(page)
    page.add_init_script("""localStorage.setItem('nyt_token','ci-site-token');
        localStorage.setItem('chat_client_id','user_test1');
        localStorage.setItem('nyhelp-v2',JSON.stringify({account:false,caseId:'guest-case',sessionId:'sess',secret:'secret'}));""")
    page.goto(origin+"/support")
    expect(page.locator("#nyhelp .status span")).to_have_text("Вход не подтверждён")
    assert page.evaluate("window.__sockets.filter(s=>s.url.includes('/support/ws/')).length")==0
    assert "/api/support/v2/guest-session" not in calls
    context.close()


if __name__=="__main__":
    engine=os.environ.get("ADMIN_BROWSER","chromium")
    with sync_playwright() as p:
        browser=getattr(p,engine).launch(headless=True)
        try:
            run(browser)
            support_protocol(browser)
            account_support_protocol(browser)
            support_v2_account_protocol(browser)
            support_v2_keeps_guest_and_blocks_bad_token(browser)
            print(engine+": 6 owner sizes, 3 staff roles, guest and account protocol passed")
        finally:
            browser.close()
