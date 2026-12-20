"""News editor UI tests with mock API, no production access."""
import os
import re
import io
import base64
import json
import zipfile
from urllib.parse import urlsplit, parse_qs
import pytest
pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright, expect
from test_admin_browser import fixture, select, no_horizontal_overflow

def run(browser,width,height,role):
    origin="https://admin.test"
    context=browser.new_context(viewport={"width":width,"height":height},service_workers="block",accept_downloads=True)
    page=context.new_page()
    items=[]
    writes=[]
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    def handle(route):
        path=urlsplit(route.request.url).path
        if path=="/api/admin/site-news/export":
            buf=io.BytesIO()
            with zipfile.ZipFile(buf,"w") as z:z.writestr("manifest.json",json.dumps({"count":len(items)}))
            return route.fulfill(status=200,content_type="application/zip",body=buf.getvalue())
        if path=="/api/admin/site-news/cover":
            if route.request.method=="POST":
                assert items and int(parse_qs(urlsplit(route.request.url).query)["version"][0])==items[0]["version"]
                items[0]={**items[0],"cover_size":100,"version":items[0]["version"]+1}
                return route.fulfill(json={"ok":True,"item":items[0]})
            return route.fulfill(status=200,content_type="image/png",body=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNIMToBAAJcAV9HJXTbAAAAAElFTkSuQmCC"))
        if path=="/api/admin/site-news":
            if route.request.method=="POST":
                data=route.request.post_data_json
                writes.append(data)
                item={**data,"version":data["version"]+1,"cover_size":items[0]["cover_size"] if items else 0,"published_at":"2026-12-14T12:00:00Z" if data["visible"] else None}
                items[:]=[item]
                return route.fulfill(json={"ok":True,"item":item})
            return route.fulfill(json={"ok":True,"items":items})
        return fixture(route,role) if route.request.url.startswith(origin+"/") else route.abort()
    # Intercept network requests only. Browser-local blob: URLs are used by
    # the real image preview and ZIP download; they must not be aborted.
    page.route(re.compile(r"^https?://"),handle)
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
        page.locator("#newsFile").set_input_files({"name":"cover.png","mimeType":"image/png","buffer":base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNIMToBAAJcAV9HJXTbAAAAAElFTkSuQmCC")})
        page.locator("#newsPreview").click()
        image=page.locator("#newsPreviewBox img")
        expect(image).to_be_visible()
        page.wait_for_function("document.querySelector('#newsPreviewBox img')?.complete === true")
        assert image.evaluate("(img)=>img.naturalWidth") == 1, "Preview image did not decode"

        expect(page.locator("#newsPreviewBox")).to_contain_text("<script>safe</script>")
        assert page.locator("#newsPreviewBox script").count()==0
        page.locator("#newsPublish").click()
        expect(page.locator("#newsList")).to_contain_text("Опубликовано")
        expect(page.locator("#newsCoverState")).to_contain_text("Обложка сохранена")
        assert items[0]["cover_size"]==100
        page.locator("#newsHide").click()
        expect(page.locator("#newsList")).to_contain_text("Не опубликовано")
        assert [x["visible"] for x in writes]==[False,True,False]
        assert [x["version"] for x in writes]==[0,2,3]
        page.locator("#newsFilter").select_option("published")
        expect(page.locator("#newsList")).to_contain_text("Ничего не найдено")
        page.locator("#newsFilter").select_option("hidden")
        expect(page.locator("#newsList")).to_contain_text("Новость НЕЙРОЯГА")
        page.locator("#newsSearch").fill("несуществующий")
        expect(page.locator("#newsList")).to_contain_text("Ничего не найдено")
        page.locator("#newsSearch").fill("платформа")
        expect(page.locator("#newsCount")).to_have_text("Показано: 1 из 1")
        with page.expect_download() as downloaded:
            page.locator("#newsExport").click()
        download=downloaded.value
        assert download.suggested_filename.startswith("neiroyaga-news-")
        with zipfile.ZipFile(download.path()) as z:assert json.loads(z.read("manifest.json"))["count"]==1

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
