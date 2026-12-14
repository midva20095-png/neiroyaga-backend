"""News editor UI tests with mock API, no production access."""
import os
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from test_admin_browser import fixture, select, no_horizontal_overflow

def run(browser,width,height,role):
    origin="https://admin.test"
    context=browser.new_context(viewport={"width":width,"height":height},service_workers="block")
    page=context.new_page()
    items=[]
    writes=[]
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    def handle(route):
        path=urlsplit(route.request.url).path
        if path=="/api/admin/site-news":
            if route.request.method=="POST":
                data=route.request.post_data_json
                writes.append(data)
                item={**data,"version":data["version"]+1,"cover_size":0,"published_at":"2026-12-14T12:00:00Z" if data["visible"] else None}
                items[:]=[item]
                return route.fulfill(json={"ok":True,"item":item})
            return route.fulfill(json={"ok":True,"items":items})
        return fixture(route,role) if route.request.url.startswith(origin+"/") else route.abort()
    page.route("**/*",handle)
    page.add_init_script("sessionStorage.setItem('ny_admin','offline-test-token')")
    try:
        page.goto(origin+"/admin/app/")
        expect(page.locator("#adminnav")).to_be_attached()
        if role!="owner":
            assert page.locator('[data-t="news"]').count()==0
            return
        select(page,"news",width)
        expect(page.locator("#newsList")).to_contain_text("Публикаций пока нет")
        page.locator("#newsNew").click()
        page.locator("#newsTitle").fill("Новость НЕЙРОЯГА")
        page.locator("#newsCategory").fill("Платформа")
        page.locator("#newsBody").fill("Текст <script>safe</script>")
        page.locator("#newsPreview").click()
        expect(page.locator("#newsPreviewBox")).to_contain_text("<script>safe</script>")
        assert page.locator("#newsPreviewBox script").count()==0
        page.locator("#newsSave").click()
        expect(page.locator("#newsList")).to_contain_text("Не опубликовано")
        page.locator("#newsPublish").click()
        expect(page.locator("#newsList")).to_contain_text("Опубликовано")
        page.locator("#newsHide").click()
        expect(page.locator("#newsList")).to_contain_text("Не опубликовано")
        assert [x["visible"] for x in writes]==[False,True,False]
        assert [x["version"] for x in writes]==[0,1,2]
        no_horizontal_overflow(page,width)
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
            for role in ("support","moderator","finance"):run(browser,390,844,role)
            print(engine+": news creation, safe preview, publication, unpublish, owner/staff UI passed")
        finally:browser.close()
