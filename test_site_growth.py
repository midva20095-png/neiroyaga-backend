"""Local tests; never use production keys or databases."""
import os
import time
import unittest
import uuid
import datetime as dt

import asyncpg
import httpx
from fastapi import FastAPI, Request
from site_growth import choice, campaign_fields, event_fields, install

KEY="ci-test-key-"+"a"*32
def consent(bits="11"):
    return "v3."+bits+"."+str(int(time.time())+3600)

class Validation(unittest.TestCase):
    def test_choice(self):
        self.assertEqual(choice("v3.10.1700000001",1700000000),(True,False))
        self.assertEqual(choice("v3.01.1700000001",1700000000),(False,True))
        for raw in ("", "v2-essential.1700000001","v3.11.1699999999","v3.11.1900000000","v3.21.1700000001"):
            self.assertEqual(choice(raw,1700000000),(False,False))
    def test_no_raw_urls_or_identity(self):
        for data in ({"kind":"page_view","dimension":"/kabinet?email=example@test.invalid"},{"kind":"page_view","dimension":"/unknown"},{"kind":"page_view","dimension":"/","email":"example@test.invalid"},{"kind":"ad_click","dimension":"not-a-uuid"}):
            with self.assertRaises(ValueError):event_fields(data)
        self.assertEqual(event_fields({"kind":"page_view","dimension":"/"}),("page_view","/"))
    def test_campaign_targets(self):
        payload={"id":str(uuid.uuid4()),"title":"Example","description":"Test","target":"/aiayaga?open=image","enabled":False,"version":0}
        self.assertEqual(campaign_fields(payload)[3],payload["target"])
        for target in ("//example.com","https://example.com","/kabinet?email=test","javascript:alert(1)"):
            with self.assertRaises(ValueError):campaign_fields({**payload,"target":target})

@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=3)
        app=FastAPI()
        @app.middleware("http")
        async def fake_session(r:Request,call_next):
            r.state.admin_role=r.headers.get("x-test-role")
            return await call_next(r)
        self.service=install(app,lambda r:bool(r.state.admin_role),lambda:self.pool,lambda:KEY)
        await self.service.pool()
        async with self.pool.acquire() as c:
            await c.execute("TRUNCATE site_growth_daily_v1,site_growth_campaign_v1")
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test")
        self.admin={"x-test-role":"owner"}
        self.public={"x-site-growth-key":KEY,"x-site-choice":consent()}
    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()
    async def test_permissions_and_gate(self):
        self.assertEqual((await self.client.get("/api/admin/site-growth")).status_code,401)
        self.assertEqual((await self.client.get("/api/admin/site-growth",headers={"x-test-role":"support"})).status_code,403)
        payload={"kind":"page_view","dimension":"/"}
        self.assertEqual((await self.client.post("/api/site-growth/event",json=payload)).status_code,403)
        for bits in ("00","01"):
            self.assertEqual((await self.client.post("/api/site-growth/event",json=payload,headers={**self.public,"x-site-choice":consent(bits)})).status_code,403)
        self.assertEqual((await self.client.get("/api/site-growth/campaign",headers={**self.public,"x-site-choice":consent("10")})).status_code,403)
        self.assertEqual((await self.client.post("/api/site-growth/event",json={**payload,"token":"secret"},headers=self.public)).status_code,400)
        self.assertEqual((await self.client.get("/api/admin/site-growth",headers=self.admin)).json()["items"],[])
    async def test_campaign_and_aggregates(self):
        ident=str(uuid.uuid4())
        campaign={"id":ident,"title":"Example","description":"Text","target":"/aiayaga","enabled":True,"version":0}
        r=await self.client.post("/api/admin/site-growth/campaign",json=campaign,headers=self.admin)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual((await self.client.post("/api/admin/site-growth/campaign",json=campaign,headers=self.admin)).status_code,409)
        self.assertEqual((await self.client.get("/api/site-growth/campaign",headers=self.public)).json()["campaign"]["id"],ident)
        for kind,dimension in (("page_view","/"),("page_view","/"),("ad_impression",ident),("ad_click",ident)):
            r=await self.client.post("/api/site-growth/event",json={"kind":kind,"dimension":dimension},headers=self.public)
            self.assertEqual(r.status_code,200,r.text)
        report=(await self.client.get("/api/admin/site-growth",headers=self.admin)).json()
        self.assertEqual({x["kind"]:x["count"] for x in report["items"]},{"page_view":2,"ad_impression":1,"ad_click":1})
        self.assertEqual(len(report["daily"]),3)
        self.assertTrue((await self.client.post("/api/admin/site-growth/campaign",json={**campaign,"enabled":False,"version":1},headers=self.admin)).json()["ok"])
        self.assertIsNone((await self.client.get("/api/site-growth/campaign",headers=self.public)).json()["campaign"])
        self.assertEqual((await self.client.post("/api/site-growth/event",json={"kind":"ad_click","dimension":ident},headers=self.public)).status_code,404)
    async def test_retention(self):
        old=dt.datetime.now(dt.timezone.utc).date()-dt.timedelta(days=90)
        async with self.pool.acquire() as c:
            await c.execute("INSERT INTO site_growth_daily_v1 VALUES($1,'page_view','/',1)",old)
        self.service.cleanup_day=None
        await self.service.pool()
        async with self.pool.acquire() as c:
            self.assertEqual(await c.fetchval("SELECT count(*) FROM site_growth_daily_v1"),0)
