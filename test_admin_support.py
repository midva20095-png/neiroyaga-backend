"""Admin archive checks on local CI PostgreSQL only."""
import os
import unittest
import uuid
from pathlib import Path

import asyncpg
import httpx
from fastapi import FastAPI
from admin_support import install, validate_workflow


class WorkflowValidation(unittest.TestCase):
    def test_invalid_workflow(self):
        for data in ({"case_id":"bad"}, {"case_id":str(uuid.uuid4()),"stage":"bad","version":0},
                     {"case_id":str(uuid.uuid4()),"stage":"new","version":True}):
            with self.assertRaises(ValueError):
                validate_workflow(data)


@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class SupportIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=3)
        app=FastAPI()
        self.service=install(app,lambda r:r.headers.get("x-admin-token")=="ci",lambda:self.pool)
        await self.service.pool()
        self.id=uuid.uuid4()
        async with self.pool.acquire() as con:
            await con.execute(Path("support_pack/schema-draft.sql").read_text())
            await con.execute("TRUNCATE admin_case_workflow_v1,support_delivery_outbox_v2,support_case_message_v2,support_case_v2 RESTART IDENTITY")
            await con.execute("INSERT INTO support_case_v2(id,owner_kind,owner_key,guest_secret_hash) VALUES($1,'guest','test-visitor','test-hash')",self.id)
            await con.execute("INSERT INTO support_case_message_v2(case_id,client_message_id,role,body) VALUES($1,$2,'user','hello')",self.id,uuid.uuid4())
            await con.execute("INSERT INTO support_case_message_v2(case_id,client_message_id,role,body,attachment_key) VALUES($1,$2,'operator','data:private','test-key')",self.id,uuid.uuid4())
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test",headers={"x-admin-token":"ci"})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()

    async def test_archive_private_and_workflow_separate(self):
        p="/api/admin/support"
        self.assertEqual((await self.client.get(p+"/cases",headers={"x-admin-token":"bad"})).status_code,401)
        r=(await self.client.get(p+"/cases",params={"stage":"new","q":"visitor"})).json()
        self.assertEqual(r["total"],1)
        self.assertNotIn("guest_secret_hash",r["items"][0])
        detail=(await self.client.get(p+"/case/"+str(self.id))).json()
        self.assertTrue(detail["items"][0]["attachment"])
        self.assertIsNone(detail["items"][0]["text"])
        self.assertEqual(detail["items"][1]["text"],"hello")
        data={"case_id":str(self.id),"stage":"resolved","note":"internal only","version":0}
        self.assertTrue((await self.client.post(p+"/workflow",json=data)).json()["ok"])
        self.assertEqual((await self.client.post(p+"/workflow",json=data)).status_code,409)
        r=(await self.client.get(p+"/cases",params={"stage":"resolved"})).json()
        self.assertEqual(r["total"],1)
        self.assertEqual(r["items"][0]["chat_status"],"active")
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT status FROM support_case_v2 WHERE id=$1",self.id),"active")
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM support_case_message_v2"),2)
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM support_delivery_outbox_v2"),0)

    async def test_live_history_is_read_only_and_scoped(self):
        async with self.pool.acquire() as con:
            await con.execute("""CREATE TABLE IF NOT EXISTS support_msgs(
                id BIGSERIAL PRIMARY KEY, client_id TEXT NOT NULL, role TEXT NOT NULL,
                payload TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
                TRUNCATE support_msgs RESTART IDENTITY;
                INSERT INTO support_msgs(client_id,role,payload) VALUES
                ('acc_ci','user','hello'),('acc_ci','operator','data:image/png;base64,secret'),
                ('acc_other','user','unrelated');""")
        p="/api/admin/support/live-history"
        self.assertEqual((await self.client.get(p,params={"client_id":"acc_ci"},headers={"x-admin-token":"bad"})).status_code,401)
        r=(await self.client.get(p,params={"client_id":"acc_ci"})).json()
        self.assertEqual(len(r["items"]),2)
        self.assertTrue(r["items"][0]["attachment"])
        self.assertIsNone(r["items"][0]["text"])
        self.assertEqual(r["items"][1]["text"],"hello")
        older=(await self.client.get(p,params={"client_id":"acc_ci","before":r["items"][0]["id"]})).json()
        self.assertEqual(len(older["items"]),1)
        self.assertEqual((await self.client.get(p,params={"client_id":"guest_ci"})).json()["items"],[])
        async with self.pool.acquire() as con:
            self.assertEqual(await con.fetchval("SELECT COUNT(*) FROM support_msgs"),3)

    async def test_cursor_and_missing(self):
        p="/api/admin/support/case/"
        first=(await self.client.get(p+str(self.id))).json()
        older=(await self.client.get(p+str(self.id),params={"before":first["items"][0]["id"]})).json()
        self.assertEqual(len(older["items"]),1)
        self.assertEqual((await self.client.get(p+str(uuid.uuid4()))).status_code,404)


@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class HallIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import ast
        from fastapi import Request
        from fastapi.responses import JSONResponse
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=3)
        async with self.pool.acquire() as con:
            await con.execute("""CREATE TABLE IF NOT EXISTS users(email TEXT PRIMARY KEY,nick TEXT);
                CREATE TABLE IF NOT EXISTS hall_messages(id BIGSERIAL PRIMARY KEY,email TEXT,text TEXT,hidden BOOL DEFAULT FALSE,created_at TIMESTAMPTZ DEFAULT now());
                CREATE TABLE IF NOT EXISTS hall_bans(email TEXT PRIMARY KEY,created_at TIMESTAMPTZ DEFAULT now());
                TRUNCATE users,hall_messages,hall_bans RESTART IDENTITY;
                INSERT INTO users VALUES('ci@example.test','CI');
                INSERT INTO hall_messages(email,text,hidden) SELECT 'ci@example.test','hello '||i,i%2=0 FROM generate_series(1,170) i;""")
        # Exercise the actual administrative functions without booting production services.
        tree=ast.parse(Path("main.py").read_text())
        nodes=[n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name in {"admin_hall","admin_hall_hide"}]
        for node in nodes:
            node.decorator_list=[]
        mod=ast.Module(body=nodes,type_ignores=[])
        scope={"Request":Request,"JSONResponse":JSONResponse,"db_pool":self.pool,"db_ready":lambda:True,
               "check_admin":lambda r:r.headers.get("x-admin-token")=="ci","_admin_denied":lambda:JSONResponse({"ok":False},401)}
        exec(compile(mod,"main-admin-routes","exec"),scope)
        app=FastAPI()
        app.get("/api/admin/hall")(scope["admin_hall"])
        app.post("/api/admin/hall/hide")(scope["admin_hall_hide"])
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test",headers={"x-admin-token":"ci"})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()

    async def test_filters_cursor_and_missing(self):
        p="/api/admin/hall"
        r=(await self.client.get(p,params={"q":"hello","visibility":"hidden"})).json()
        self.assertEqual(len(r["messages"]),80)
        self.assertTrue(r["more"])
        self.assertTrue(all(m["hidden"] for m in r["messages"]))
        older=(await self.client.get(p,params={"q":"hello","visibility":"hidden","before":r["messages"][-1]["id"]})).json()
        self.assertEqual(len(older["messages"]),5)
        self.assertFalse(older["more"])
        self.assertFalse((await self.client.post(p+"/hide",json={"id":99999})).json()["ok"])
        self.assertTrue((await self.client.post(p+"/hide",json={"id":1,"hidden":True})).json()["ok"])
