"""Role and staff authentication tests on disposable CI database only."""
import os
import unittest
from unittest.mock import AsyncMock
import asyncpg
import httpx
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from admin_security import install, AdminSecurity, AdminSecurityMiddleware
from admin_staff import permitted,password_hash,password_matches,staff_fields


class Permissions(unittest.TestCase):
    def test_exact_permissions(self):
        for role in ("support","moderator","finance","unknown"):
            for method,path in (("POST","/api/admin/credits"),("POST","/api/admin/site-models"),
                                ("POST","/api/admin/staff"),("GET","/api/admin/sessions"),
                                ("POST","/api/admin/push/subscribe"),("POST","/api/admin/forum/purge"),
                                ("POST","/api/admin/expenses"),("GET","/api/admin/user/abc")):
                self.assertFalse(permitted(role,method,path),(role,path))
        self.assertTrue(permitted("moderator","POST","/api/admin/hall/hide"))
        self.assertTrue(permitted("finance","GET","/api/admin/payments"))
        self.assertTrue(permitted("support","GET","/api/admin/support/case/00000000-0000-0000-0000-000000000001"))
        self.assertFalse(permitted("support","POST","/api/admin/support/case/00000000-0000-0000-0000-000000000001"))
        self.assertTrue(permitted("owner","POST","/api/admin/credits"))

    def test_hash(self):
        value="example-passphrase"
        stored=password_hash(value)
        self.assertNotIn(value,stored)
        self.assertTrue(password_matches(value,stored))
        self.assertFalse(password_matches("incorrect-password",stored))
        with self.assertRaises(ValueError):
            password_hash("short")


@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class StaffIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=3)
        app=FastAPI()
        self.security=install(app,lambda:self.pool)
        await self.security.pool()
        async with self.pool.acquire() as con:
            await con.execute("TRUNCATE admin_staff_v1,admin_staff_login_limit_v1,admin_sessions_v1,admin_action_log_v1 RESTART IDENTITY")
        @app.post("/api/admin/credits")
        async def credits():
            return {"ok":True}
        @app.post("/api/admin/support/workflow")
        async def workflow():
            return {"ok":True}
        @app.get("/api/admin/payments")
        async def payments():
            return {"ok":True}
        self.owner=await self.security.issue()
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test",headers={"x-admin-token":self.owner})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()

    async def create(self,login="operator",role="support"):
        data={"login":login,"name":"CI employee","role":role,"password":"test-passphrase-123"}
        self.assertTrue((await self.client.post("/api/admin/staff",json=data)).json()["ok"])
        r=await self.client.post("/api/admin/staff/login",json={"login":login,"password":data["password"]})
        self.assertEqual(r.status_code,200)
        return {"x-admin-token":r.json()["token"]},data

    async def test_owner_staff_revocation_and_audit(self):
        staff,data=await self.create()
        self.assertEqual((await self.client.get("/api/admin/me",headers=staff)).json()["role"],"support")
        self.assertEqual((await self.client.post("/api/admin/credits",headers=staff,json={})).status_code,403)
        self.assertEqual((await self.client.get("/api/admin/staff",headers=staff)).status_code,403)
        self.assertEqual((await self.client.get("/api/admin/payments",headers=staff)).status_code,403)
        self.assertEqual((await self.client.post("/api/admin/support/workflow",headers=staff,json={})).status_code,200)
        audit=(await self.client.get("/api/admin/audit")).json()["items"]
        self.assertTrue(any(x["actor"]=="operator" and x["action"]=="/api/admin/support/workflow" for x in audit))
        self.assertTrue((await self.client.post("/api/admin/staff/update",json={**data,"role":"finance","enabled":True,"password":""})).json()["ok"])
        self.assertEqual((await self.client.get("/api/admin/me",headers=staff)).status_code,401)
        r=await self.client.post("/api/admin/staff/login",json={"login":data["login"],"password":data["password"]})
        finance={"x-admin-token":r.json()["token"]}
        self.assertEqual((await self.client.get("/api/admin/payments",headers=finance)).status_code,200)
        self.assertEqual((await self.client.post("/api/admin/support/workflow",headers=finance,json={})).status_code,403)
        self.assertEqual((await self.client.post("/api/admin/credits",json={})).status_code,200)
        self.assertTrue((await self.client.post("/api/admin/staff/update",json={**data,"enabled":False,"password":""})).json()["ok"])
        self.assertEqual((await self.client.get("/api/admin/me",headers=finance)).status_code,401)
        self.assertEqual((await self.client.post("/api/admin/staff/login",json={"login":data["login"],"password":data["password"]})).status_code,401)

    async def test_persistent_limit(self):
        for _ in range(5):
            r=await self.client.post("/api/admin/staff/login",json={"login":"nonexistent","password":"test-passphrase-123"})
            self.assertEqual(r.status_code,401)
        r=await self.client.post("/api/admin/staff/login",json={"login":"nonexistent","password":"test-passphrase-123"})
        self.assertEqual(r.status_code,429)
