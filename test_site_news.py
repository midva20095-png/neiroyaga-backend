"""News tests use isolated PostgreSQL in CI, never production."""
import datetime as dt
import io
import json
import hashlib
import zipfile
import os
import unittest
import uuid
from xml.etree import ElementTree as ET
import asyncpg
import httpx
from fastapi import FastAPI, Request
from PIL import Image
from site_news import fields,image_cover,xml_feed,install,MAX_COVER

def picture():
    stream=io.BytesIO()
    Image.new("RGB",(900,600),(90,40,150)).save(stream,"PNG")
    return stream.getvalue()

class Validation(unittest.TestCase):
    def test_cover(self):
        data=image_cover(picture())
        self.assertLessEqual(len(data),MAX_COVER)
        with Image.open(io.BytesIO(data)) as im:self.assertEqual(im.format,"WEBP")
        with self.assertRaises(Exception):image_cover(b"<svg/>")
    def test_xml_and_validation(self):
        ident=uuid.uuid4()
        item={"id":ident,"title":"A & B <title>","body":"<script>alert(1)</script>\nТекст","category":"Новости","visible":True,"version":1,"published_at":dt.datetime.now(dt.timezone.utc),"cover_size":123}
        xml=xml_feed([item],"https://babayagaland.ru")
        node=ET.fromstring(xml).find("./channel/item")
        self.assertEqual(node.findtext("title"),item["title"])
        self.assertIn("&lt;script&gt;",node.findtext("description"))
        self.assertEqual(node.findtext("guid"),"urn:uuid:"+str(ident))
        self.assertEqual(node.find("enclosure").get("type"),"image/webp")
        self.assertEqual(node.findtext("link"),"https://babayagaland.ru/novosti?article="+str(ident))
        payload={k:item[k] for k in ("id","title","body","category","visible","version")}
        payload["id"]=str(ident)
        self.assertEqual(fields(payload)[0],ident)
        for invalid in ({**payload,"body":""},{**payload,"category":"\x00"},{**payload,"version":True},{**payload,"unknown":1}):
            with self.assertRaises(ValueError):fields(invalid)

@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=2)
        app=FastAPI()
        @app.middleware("http")
        async def session(r:Request,call_next):
            r.state.admin_role=r.headers.get("x-test-role")
            return await call_next(r)
        self.service=install(app,lambda r:bool(r.state.admin_role),lambda:self.pool)
        await self.service.pool()
        async with self.pool.acquire() as c:await c.execute("TRUNCATE site_news_v1")
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test")
        self.owner={"x-test-role":"owner"}
    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()
    async def test_editor_lifecycle(self):
        p="/api/admin/site-news"
        ident=str(uuid.uuid4())
        article={"id":ident,"title":"Новости","category":"ИИ","body":"Первая строка\nВторая строка","visible":False,"version":0}
        self.assertEqual((await self.client.get(p)).status_code,401)
        self.assertEqual((await self.client.post(p,json=article,headers={"x-test-role":"support"})).status_code,403)
        saved=await self.client.post(p,json=article,headers=self.owner)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual((await self.client.post(p,json=article,headers=self.owner)).status_code,409)
        self.assertEqual(len(ET.fromstring((await self.client.get("/api/site-news/rss")).content).findall("./channel/item")),0)
        self.assertEqual((await self.client.post(p+"/cover",params={"id":ident,"version":1},content=b"not image",headers=self.owner)).status_code,400)
        up=await self.client.post(p+"/cover",params={"id":ident,"version":1},content=picture(),headers=self.owner)
        self.assertEqual(up.status_code,200,up.text)
        self.assertEqual(up.json()["item"]["version"],2)
        self.assertEqual((await self.client.get("/api/site-news/cover/"+ident)).status_code,404)
        self.assertEqual((await self.client.get(p+"/cover",params={"id":ident},headers=self.owner)).headers["content-type"],"image/webp")
        published=await self.client.post(p,json={**article,"visible":True,"version":2},headers=self.owner)
        self.assertEqual(published.status_code,200,published.text)
        first_date=published.json()["item"]["published_at"]
        self.assertTrue(first_date)
        feed=await self.client.get("/api/site-news/rss",params={"origin":"https://neiroyaga-website-production.up.railway.app"})
        item=ET.fromstring(feed.content).find("./channel/item")
        self.assertEqual(item.findtext("guid"),"urn:uuid:"+ident)
        self.assertTrue(item.findtext("link").startswith("https://neiroyaga-website-production.up.railway.app/novosti"))
        self.assertEqual((await self.client.get("/api/site-news/cover/"+ident)).headers["content-type"],"image/webp")
        self.assertEqual((await self.client.get("/api/site-news/rss",params={"origin":"https://other.test"})).status_code,400)
        removed=await self.client.post(p+"/remove-cover",params={"id":ident,"version":3},headers=self.owner)
        self.assertEqual(removed.json()["item"]["cover_size"],0)
        hidden=await self.client.post(p,json={**article,"visible":False,"version":4},headers=self.owner)
        self.assertEqual(hidden.status_code,200,hidden.text)
        self.assertEqual(hidden.json()["item"]["published_at"],first_date)
        self.assertEqual(len(ET.fromstring((await self.client.get("/api/site-news/rss")).content).findall("./channel/item")),0)
        self.assertEqual((await self.client.get("/api/site-news/cover/"+ident)).status_code,404)
        again=await self.client.post(p,json={**article,"visible":True,"version":5},headers=self.owner)
        self.assertEqual(again.json()["item"]["published_at"],first_date)

    async def test_archive_export(self):
        p="/api/admin/site-news"
        for role,expected in ((None,401),("support",403),("finance",403),("moderator",403)):
            headers={"x-test-role":role} if role else {}
            self.assertEqual((await self.client.get(p+"/export",headers=headers)).status_code,expected)
        empty=await self.client.get(p+"/export",headers=self.owner)
        self.assertEqual(empty.status_code,200,empty.text)
        with zipfile.ZipFile(io.BytesIO(empty.content)) as z:
            self.assertEqual(json.loads(z.read("manifest.json"))["count"],0)
        ids=[str(uuid.uuid4()),str(uuid.uuid4())]
        for i,ident in enumerate(ids):
            article={"id":ident,"title":"Архив "+str(i),"body":"Текст & <b>без HTML</b>","category":"Новости","visible":bool(i),"version":0}
            result=await self.client.post(p,json=article,headers=self.owner)
            self.assertEqual(result.status_code,200,result.text)
        cover=await self.client.post(p+"/cover",params={"id":ids[0],"version":1},content=picture(),headers=self.owner)
        self.assertEqual(cover.status_code,200,cover.text)
        response=await self.client.get(p+"/export",headers=self.owner)
        self.assertEqual(response.status_code,200,response.text[:200])
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.assertEqual(response.headers["content-type"],"application/zip")
        self.assertEqual(int(response.headers["content-length"]),len(response.content))
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            self.assertIsNone(z.testzip())
            manifest=json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["format"],"neiroyaga-site-news-v1")
            self.assertEqual(manifest["count"],2)
            items={r["id"]:r for r in manifest["items"]}
            self.assertFalse(items[ids[0]]["visible"])
            self.assertTrue(items[ids[1]]["visible"])
            self.assertEqual(items[ids[0]]["version"],2)
            self.assertEqual(items[ids[0]]["body"],"Текст & <b>без HTML</b>")
            media=z.read(items[ids[0]]["cover_file"])
            self.assertEqual(hashlib.sha256(media).hexdigest(),items[ids[0]]["cover_sha256"])
            self.assertEqual(media,(await self.client.get(p+"/cover",params={"id":ids[0]},headers=self.owner)).content)
            self.assertEqual(set(z.namelist()),{"manifest.json","covers/"+ids[0]+".webp"})
        # Export is read-only, and unpublished cover remains private.
        self.assertEqual((await self.client.get("/api/site-news/cover/"+ids[0])).status_code,404)
        self.assertEqual(len((await self.client.get(p,headers=self.owner)).json()["items"]),2)
