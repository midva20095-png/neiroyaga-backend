"""Offline owner UI and staff restrictions. No production endpoints."""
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
    campaigns=[]
    writes=[]
    def handle(route):
        path=urlsplit(route.request.url).path
        if path=="/api/admin/site-growth":
            return route.fulfill(json={"ok":True,"configured":True,"days":30,"retention":90,"timezone":"UTC","items":[{"kind":"page_view","dimension":"/","count":42}],"daily":[{"day":"2026-12-14","kind":"page_view","count":42}],"campaigns":campaigns,"targets":["/","/aiayaga"]})
        if path=="/api/admin/site-growth/campaign":
            data=route.request.post_data_json
            writes.append(data)
            campaigns[:]=[{**data,"version":data["version"]+1}]
            return route.fulfill(json={"ok":True,"version":campaigns[0]["version"]})
        if path=="/api/admin/privacy":
            return route.fulfill(json={"ok":True,"policy_version":"v3","retention_days":180,"analytics_enabled_by_cookie_module":True,"advertising_enabled_by_cookie_module":True,"server_acknowledgement_log":False,"items":[]})
        return fixture(route,role) if route.request.url.startswith(origin+"/") else route.abort()
    page.route("**/*",handle)
    page.add_init_script("sessionStorage.setItem('ny_admin','offline-test-token')")
    try:
        page.goto(origin+"/admin/app/")
        expect(page.locator("#adminnav")).to_be_attached()
        if role!="owner":
            assert page.locator('[data-t="growth"],[data-t="privacy"]').count()==0
            return
        select(page,"privacy",width)
        expect(page.locator("#privacyInventory")).to_contain_text("v3")
        select(page,"growth",width)
        expect(page.locator("#growthReport")).to_contain_text("42")
        expect(page.locator("#growthTitle")).to_be_attached()
        no_horizontal_overflow(page,width)
        page.locator("#growthTitle").fill("Тестовая кампания")
        page.locator("#growthDescription").fill("Тест")
        page.locator("#growthTarget").select_option("/aiayaga")
        page.locator("#growthEnabled").check()
        page.locator("#growthSave").click()
        expect(page.locator("#growthList")).to_contain_text("Тестовая кампания")
        assert len(writes)==1 and writes[0]["enabled"] is True
        page.locator("#growthList button").click()
        page.locator("#growthEnabled").uncheck()
        page.locator("#growthSave").click()
        expect(page.locator("#growthList")).to_contain_text("Остановлена")
        assert len(writes)==2 and writes[1]["version"]==1 and writes[1]["enabled"] is False
        assert not errors,errors
    finally:
        context.close()

if __name__=="__main__":
    engine=os.environ.get("ADMIN_BROWSER","chromium")
    with sync_playwright() as p:
        browser=getattr(p,engine).launch(headless=True)
        try:
            run(browser,390,844,"owner")
            run(browser,1440,900,"owner")
            for role in ("support","moderator","finance"):
                run(browser,390,844,role)
            print(engine+": privacy and growth editor, owner/staff UI passed")
        finally:
            browser.close()
