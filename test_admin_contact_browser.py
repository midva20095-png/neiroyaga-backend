"""Owner inbox UI smoke; no production requests."""
import os
from urllib.parse import urlsplit
import pytest
pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright, expect
from test_admin_browser import fixture, select, no_horizontal_overflow

def run(browser,width,height,role):
    origin="https://admin.test"
    context=browser.new_context(viewport={"width":width,"height":height},service_workers="block")
    page=context.new_page()
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    item={"id":"00000000-0000-4000-8000-000000000001","kind":"copyright","name":"Тестовый клиент","email":"ci@example.test","phone":"","url":"https://example.test/page","message":"Текст <script>без HTML</script>","consent_version":"contact-v1","created_at":"2026-12-15T12:00:00Z","status":"new","version":1}
    writes=[]
    removed=[]
    def handle(route):
        path=urlsplit(route.request.url).path
        if path=="/api/admin/site-contact":
            return route.fulfill(json={"ok":True,"items":[] if removed else [item],"total":0 if removed else 1,"limit":50,"configured":True})
        if path=="/api/admin/site-contact/delete":
            removed.append(route.request.post_data_json)
            return route.fulfill(json={"ok":True})
        if path=="/api/admin/site-contact/status":
            data=route.request.post_data_json
            writes.append(data)
            item.update(status=data["status"],version=data["version"]+1)
            return route.fulfill(json={"ok":True,"item":item})
        return fixture(route,role) if route.request.url.startswith(origin+"/") else route.abort()
    page.route("**/*",handle)
    page.add_init_script("sessionStorage.setItem('ny_admin','offline-test-token')")
    try:
        page.goto(origin+"/admin/app/")
        expect(page.locator("#adminnav")).to_be_attached()
        if role!="owner":
            assert page.locator('[data-t="contact"]').count()==0
            return
        select(page,"contact",width)
        expect(page.locator("#contactList")).to_contain_text("Тестовый клиент")
        page.locator("#contactList button").click()
        expect(page.locator("#contactDetail")).to_contain_text("Текст <script>без HTML</script>")
        assert page.locator("#contactDetail script").count()==0
        page.locator("#contactDetail select").select_option("in_progress")
        page.locator("#contactSave").click()
        expect(page.locator("#contactSaveState")).to_have_text("Статус сохранён")
        assert writes==[{"id":item["id"],"status":"in_progress","version":1}]
        assert page.locator("#contactDelete").count()==0
        page.locator("#contactDetail select").select_option("closed")
        page.locator("#contactSave").click()
        expect(page.locator("#contactDelete")).to_be_visible()
        page.once("dialog",lambda dialog:dialog.dismiss())
        page.locator("#contactDelete").click()
        assert not removed
        page.once("dialog",lambda dialog:dialog.accept())
        page.locator("#contactDelete").click()
        expect(page.locator("#contactList")).to_contain_text("Обращений нет.")
        assert removed==[{"id":item["id"],"version":3,"confirm":True}]

        no_horizontal_overflow(page,width)
        assert not errors,errors
    finally:context.close()

if __name__=="__main__":
    engine=os.environ.get("ADMIN_BROWSER","chromium")
    with sync_playwright() as p:
        browser=getattr(p,engine).launch(headless=True)
        try:
            run(browser,390,844,"owner")
            run(browser,1440,900,"owner")
            for role in ("support","moderator","finance"):run(browser,390,844,role)
            print(engine+": site forms inbox, status and role restrictions passed")
        finally:browser.close()
