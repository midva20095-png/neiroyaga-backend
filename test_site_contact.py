import os
import unittest
import uuid
import asyncpg
import httpx
from fastapi import FastAPI, Request
from site_contact import fields,install

KEY="ci-forms-key-"+"a"*32
def sample(kind="about"):
    return {"id":str(uuid.uuid4()),"kind":kind,"name":"Тест","email":"ci@example.test","phone":"","url":"https://example.test/page" if kind=="copyright" else "","message":"Тестовое обращение","consent":True}

class Validation(unittest.TestCase):
    def test_fields(self):
        self.assertEqual(fields(sample())[1],"about")
        self.assertEqual(fields(sample("copyright"))[1],"copyright")
        for d in ({"consent":False},{"email":"bad"},{"message":"x"*1001},{"name":""},{"url":"https://example.test"},{"unknown":1}):
            with self.assertRaises(ValueError):fields({**sample(),**d})
        for url in ("javascript:alert(1)","https://user:pass@example.test",""):
            with self.assertRaises(ValueError):fields({**sample("copyright"),"url":url})

@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database only")
class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=2)
        app=FastAPI()
        @app.middleware("http")
        async def session(r:Request,call_next):
            r.state.admin_role=r.headers.get("x-test-role")
            return await call_next(r)
        self.svc=install(app,lambda r:bool(r.state.admin_role),lambda:self.pool,lambda:KEY)
        await self.svc.pool()
        async with self.pool.acquire() as c:await c.execute("TRUNCATE site_contact_v1")
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test")
        self.owner={"x-test-role":"owner"}
        self.public={"x-site-forms-key":KEY}
    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()
    async def test_forms_lifecycle(self):
        p="/api/site-contact"
        a="/api/admin/site-contact"
        data=sample()
        self.assertEqual((await self.client.post(p,json=data)).status_code,403)
        self.assertEqual((await self.client.post(p,json={**data,"consent":False},headers=self.public)).status_code,400)
        for _ in range(2):
            r=await self.client.post(p,json=data,headers=self.public)
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["id"],data["id"])
        self.assertEqual((await self.client.post(p,json={**data,"message":"Changed"},headers=self.public)).status_code,409)
        for role,status in ((None,401),("support",403),("finance",403)):
            headers={"x-test-role":role} if role else {}
            self.assertEqual((await self.client.get(a,headers=headers)).status_code,status)
        result=(await self.client.get(a,headers=self.owner)).json()
        self.assertEqual(result["total"],1)
        self.assertEqual(result["items"][0]["consent_version"],"contact-v1")
        self.assertEqual(result["items"][0]["status"],"new")
        update={"id":data["id"],"status":"in_progress","version":1}
        saved=await self.client.post(a+"/status",json=update,headers=self.owner)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual((await self.client.post(a+"/status",json=update,headers=self.owner)).status_code,409)
        self.assertEqual((await self.client.get(a,params={"status":"new"},headers=self.owner)).json()["total"],0)
        self.assertEqual((await self.client.get(a,params={"status":"in_progress"},headers=self.owner)).json()["total"],1)
        other=sample("copyright")
        self.assertEqual((await self.client.post(p,json=other,headers=self.public)).status_code,200)
        self.assertEqual((await self.client.get(a,headers=self.owner)).json()["total"],2)

    async def test_delete_closed_only(self):
        a="/api/admin/site-contact"
        data=sample("copyright")
        self.assertEqual((await self.client.post("/api/site-contact",json=data,headers=self.public)).status_code,200)
        deletion={"id":data["id"],"version":1,"confirm":True}
        self.assertEqual((await self.client.post(a+"/delete",json=deletion,headers={"x-test-role":"support"})).status_code,403)
        self.assertEqual((await self.client.post(a+"/delete",json=deletion,headers=self.owner)).status_code,409)
        self.assertEqual((await self.client.post(a+"/status",json={"id":data["id"],"version":1,"status":"closed"},headers=self.owner)).status_code,200)
        self.assertEqual((await self.client.post(a+"/delete",json={**deletion,"version":2,"confirm":False},headers=self.owner)).status_code,400)
        self.assertEqual((await self.client.post(a+"/delete",json=deletion,headers=self.owner)).status_code,409)
        self.assertEqual((await self.client.post(a+"/delete",json={**deletion,"version":2},headers=self.owner)).status_code,200)
        self.assertEqual((await self.client.get(a,headers=self.owner)).json()["total"],0)
