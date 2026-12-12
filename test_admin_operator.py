"""Operator channel integration on disposable PostgreSQL. No Telegram or real client."""
import os
import unittest
import uuid
import asyncpg
import httpx
from fastapi import FastAPI
from admin_operator import install,payload
from admin_staff import permitted

class Validation(unittest.TestCase):
    def test_payload(self):
        self.assertEqual(payload(" hello "),"hello")
        for bad in ("", "SYSTEM_CLOSE_DIALOG","CLIENT_CLOSED_DIALOG","data:text/html;base64,AAAA","data:image/png;base64,@@","x"*3001):
            with self.assertRaises(ValueError): payload(bad)
        self.assertEqual(payload("data:audio/ogg;base64,YQ=="),"data:audio/ogg;base64,YQ==")

    def test_permissions(self):
        self.assertTrue(permitted("support","POST","/api/admin/dialogs/send"))
        self.assertFalse(permitted("moderator","POST","/api/admin/dialogs/send"))
        self.assertFalse(permitted("finance","GET","/api/admin/dialogs/detail"))
        self.assertFalse(permitted("support","POST","/api/admin/credits"))

@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class OperatorIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=3)
        self.sent=[]
        self.connections={"acc_test1":{"email":"ci@example.test"},"user_test1":{"email":"ci@example.test"}}
        async def deliver(cid,body):
            self.sent.append((cid,body))
            return cid.startswith("acc_")
        app=FastAPI()
        self.service=install(app,lambda r:r.headers.get("x-admin-token")=="ci",lambda:self.pool,
                             lambda:self.connections,deliver,lambda:True,lambda email:"acc_test1" if email=="ci@example.test" else "acc_other",
                             site_account_id=lambda email:"acc_site1" if email=="ci@example.test" else "acc_site2")
        await self.service.pool()
        async with self.pool.acquire() as con:
            await con.execute("""CREATE TABLE IF NOT EXISTS users(email TEXT PRIMARY KEY,nick TEXT);
                ALTER TABLE users ADD COLUMN IF NOT EXISTS credits INTEGER DEFAULT 0;
                ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();
                ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login TIMESTAMPTZ DEFAULT now();
                ALTER TABLE users ADD COLUMN IF NOT EXISTS blocked BOOLEAN DEFAULT FALSE;
                CREATE TABLE IF NOT EXISTS payments(payment_id TEXT PRIMARY KEY,email TEXT,amount_rub NUMERIC,created_at TIMESTAMPTZ);
                CREATE TABLE IF NOT EXISTS support_msgs(id BIGSERIAL PRIMARY KEY,client_id TEXT,role TEXT,payload TEXT,created_at TIMESTAMPTZ DEFAULT now());
                TRUNCATE admin_dialog_rating_v1,admin_dialog_msg_v1,admin_dialog_v1,users,payments,support_msgs RESTART IDENTITY;
                DELETE FROM admin_support_alerts;
                INSERT INTO users(email,nick,credits) VALUES('ci@example.test','CI',10);
                INSERT INTO payments(payment_id,email,amount_rub,created_at) VALUES('test','ci@example.test',50,now());
                INSERT INTO support_msgs(client_id,role,payload) VALUES('acc_test1','user','old history');""")
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test",headers={"x-admin-token":"ci"})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()

    async def test_account_guest_privacy_and_reply(self):
        await self.service.capture("acc_test1","Hello",email="ci@example.test")
        await self.service.capture("user_test1","Guest",email="ci@example.test")
        p="/api/admin/dialogs"
        self.assertEqual((await self.client.get(p,headers={"x-admin-token":"bad"})).status_code,401)
        r=(await self.client.get(p)).json()
        self.assertEqual(r["total"],2,r)
        r=(await self.client.get(p+"/detail",params={"client_id":"acc_test1"})).json()
        self.assertEqual(r["profile"]["paid"],50,r)
        self.assertEqual(r["items"][0]["text"],"Hello")
        guest=(await self.client.get(p+"/detail",params={"client_id":"user_test1"})).json()
        self.assertIsNone(guest["profile"])
        data={"client_id":"acc_test1","request_id":str(uuid.uuid4()),"body":"Reply"}
        for _ in range(2):
            r=(await self.client.post(p+"/send",json=data)).json()
            self.assertEqual(r["state"],"socket",r)
        self.assertEqual(self.sent,[("acc_test1","Reply")])
        self.assertEqual((await self.client.post(p+"/send",json={**data,"body":"Changed"})).status_code,409)
        self.assertEqual((await self.client.post(p+"/send",json={**data,"client_id":"user_unknown","request_id":str(uuid.uuid4())})).status_code,404)
        await self.service.capture("acc_test1","Telegram reply",role="operator",actor="telegram",state="socket")
        history=(await self.client.get(p+"/history",params={"client_id":"acc_test1"})).json()
        self.assertEqual(history["items"][0]["text"],"old history")
        r=(await self.client.get(p+"/detail",params={"client_id":"acc_test1"})).json()
        self.assertEqual([x["text"] for x in r["items"]],["Hello","Reply","Telegram reply"])

    async def test_verified_site_card_and_guest_separation(self):
        await self.service.capture("acc_site1","Website support",email="ci@example.test")
        await self.service.capture("user_test1","Guest",email="ci@example.test")
        p="/api/admin/dialogs/detail"
        r=(await self.client.get(p,params={"client_id":"acc_site1"})).json()
        self.assertEqual(r["profile"]["email"],"ci@example.test",r)
        self.assertEqual(r["profile"]["paid"],50,r)
        guest=(await self.client.get(p,params={"client_id":"user_test1"})).json()
        self.assertIsNone(guest["profile"])
        self.assertIsNone(self.service.verified("acc_site1","other@example.test"))
        await self.service.capture("acc_test1","Before identity")
        await self.service.remember_account("acc_test1","ci@example.test")
        self.connections.clear()
        r=(await self.client.get(p,params={"client_id":"acc_test1"})).json()
        self.assertEqual(r["profile"]["email"],"ci@example.test",r)

    async def test_recovery_of_offline_legacy_account(self):
        self.connections.clear()
        p="/api/admin/dialogs"
        before=(await self.client.get(p+"/detail",params={"client_id":"acc_test1"})).json()
        self.assertTrue(before["ok"],before)
        self.assertIsNone(before["profile"])
        r=(await self.client.post(p+"/recover-accounts",json={"cursor":""})).json()
        self.assertEqual(r,{"ok":True,"scanned":1,"restored":1,"next_cursor":None})
        again=(await self.client.post(p+"/recover-accounts",json={"cursor":""})).json()
        self.assertEqual(again["restored"],0,again)
        rows=(await self.client.get(p,params={"q":"ci@example.test"})).json()
        self.assertEqual([x["client_id"] for x in rows["items"]],["acc_test1"])
        detail=(await self.client.get(p+"/detail",params={"client_id":"acc_test1"})).json()
        self.assertEqual(detail["profile"]["email"],"ci@example.test")
        self.assertEqual(detail["items"],[])
        history=(await self.client.get(p+"/history",params={"client_id":"acc_test1"})).json()
        self.assertEqual([x["text"] for x in history["items"]],["old history"])
        await self.service.capture("acc_site1","Site conversation",email="ci@example.test")
        site=(await self.client.get(p+"/detail",params={"client_id":"acc_site1"})).json()
        self.assertEqual(site["related_dialogs"],[{"client_id":"acc_test1","label":"Личный кабинет"}])
        await self.service.capture("user_test1","Guest",email="ci@example.test")
        await self.client.post(p+"/recover-accounts",json={"cursor":""})
        guest=(await self.client.get(p+"/detail",params={"client_id":"user_test1"})).json()
        self.assertIsNone(guest["profile"])
        self.assertEqual(guest["related_dialogs"],[])
        self.assertFalse(permitted("support","POST",p+"/recover-accounts"))

    async def test_workflow_media_and_offline(self):
        await self.service.capture("user_test1","data:image/png;base64,YQ==")
        p="/api/admin/dialogs"
        r=(await self.client.get(p+"/detail",params={"client_id":"user_test1"})).json()
        msg=r["items"][0]
        self.assertEqual(msg["media"],"photo")
        self.assertIsNone(msg["text"])
        m=(await self.client.get(p+"/media",params={"client_id":"user_test1","id":msg["id"]})).json()
        self.assertEqual(m["data"],"data:image/png;base64,YQ==")
        self.assertEqual((await self.client.get(p+"/media",params={"client_id":"acc_test1","id":msg["id"]})).status_code,404)
        data={"client_id":"user_test1","stage":"resolved","note":"internal","reported_place":"Россия, Москва","version":0}
        self.assertTrue((await self.client.post(p+"/workflow",json=data)).json()["ok"])
        self.assertEqual((await self.client.post(p+"/workflow",json=data)).status_code,409)
        send={"client_id":"user_test1","request_id":str(uuid.uuid4()),"body":"Reply"}
        self.assertEqual((await self.client.post(p+"/send",json=send)).status_code,409)
        await self.service.capture("user_test1","new question")
        self.assertEqual((await self.client.post(p+"/send",json=send)).json()["state"],"stored")
        r=(await self.client.get(p+"/detail",params={"client_id":"user_test1"})).json()
        self.assertEqual(r["stage"],"open")
        self.assertEqual(r["reported_place"],"Россия, Москва")

    async def test_inbox_triage_and_shared_replies(self):
        await self.service.capture("acc_test1","one",email="ci@example.test")
        await self.service.capture("user_test1","two")
        p="/api/admin/dialogs"
        r=(await self.client.get(p,params={"filter":"unread"})).json()
        self.assertEqual(r["total"],2,r)
        detail=(await self.client.get(p+"/detail",params={"client_id":"acc_test1"})).json()
        first=detail["items"][0]["id"]
        await self.service.capture("acc_test1","newer")
        self.assertTrue((await self.client.post(p+"/read",json={"client_id":"acc_test1","through":first})).json()["ok"])
        self.assertEqual((await self.client.post(p+"/read",json={"client_id":"user_test1","through":first})).status_code,404)
        r=(await self.client.get(p,params={"filter":"unread"})).json()
        self.assertEqual(next(x for x in r["items"] if x["client_id"]=="acc_test1")["unread"],1)
        data={"client_id":"acc_test1","stage":"open","note":"test","reported_place":"Moscow","version":0,"priority":"urgent","assigned_to":"owner"}
        self.assertTrue((await self.client.post(p+"/workflow",json=data)).json()["ok"])
        for filter in ("mine","urgent"):
            r=(await self.client.get(p,params={"filter":filter})).json()
            self.assertEqual([x["client_id"] for x in r["items"]],["acc_test1"])
        self.assertEqual((await self.client.post(p+"/workflow",json={**data,"version":1,"assigned_to":"not-an-operator"})).status_code,400)
        self.assertEqual((await self.client.get(p+"/operators")).json()["items"][0]["login"],"owner")
        reply=(await self.client.post(p+"/replies",json={"title":"CI reply","body":"Hello there"})).json()
        self.assertTrue(reply["ok"])
        self.assertTrue(any(x["id"]==reply["id"] for x in (await self.client.get(p+"/replies")).json()["items"]))
        self.assertTrue((await self.client.post(p+"/replies/delete",json={"id":reply["id"]})).json()["ok"])

    async def test_close_live_existing_protocol(self):
        from unittest.mock import AsyncMock
        await self.service.capture("acc_test1","question",email="ci@example.test")
        ws=AsyncMock()
        self.connections["acc_test1"]["ws"]=ws
        p="/api/admin/dialogs/close-live"
        self.assertTrue((await self.client.post(p,json={"client_id":"acc_test1"})).json()["ok"])
        ws.send_text.assert_awaited_once_with("SYSTEM_CLOSE_DIALOG")
        ws.close.assert_awaited_once()
        self.assertNotIn("acc_test1",self.connections)
        self.assertEqual((await self.client.post(p,json={"client_id":"acc_test1"})).status_code,409)
        r=(await self.client.get("/api/admin/dialogs/detail",params={"client_id":"acc_test1","profile":"false"})).json()
        self.assertIsNone(r["profile"])
        self.assertEqual(r["items"][0]["text"],"question")

    async def test_search_and_metrics(self):
        await self.service.capture("acc_test1","Payment QUESTION",email="ci@example.test")
        await self.service.capture("user_test1","another question")
        await self.service.capture("acc_test1","data:image/png;base64,YQ==")
        await self.service.capture("acc_test1","Checking",role="operator",actor="owner",state="socket")
        await self.service.capture("acc_test1","Reply",role="operator",actor="telegram",state="unknown")
        p="/api/admin/dialogs"
        r=(await self.client.get(p+"/search",params={"q":"question"})).json()
        self.assertEqual(len(r["items"]),2,r)
        r=(await self.client.get(p+"/search",params={"q":"question","client_id":"acc_test1"})).json()
        self.assertEqual([x["text"] for x in r["items"]],["Payment QUESTION"])
        r=(await self.client.get(p+"/search",params={"q":"base64"})).json()
        self.assertEqual(r["items"],[])
        self.assertEqual((await self.client.get(p+"/search",params={"q":"a"})).status_code,400)
        r=(await self.client.get(p+"/metrics")).json()
        self.assertEqual(r["totals"],{"incoming":3,"outgoing":2,"active_dialogs":2},r)
        self.assertEqual(r["overview"]["opened"],2)
        self.assertEqual(next(x for x in r["operators"] if x["actor"]=="telegram")["uncertain"],1)
        self.assertEqual((await self.client.get(p+"/metrics",params={"days":90})).status_code,400)
        self.assertFalse(permitted("support","GET",p+"/metrics"))
        self.assertTrue(permitted("support","GET",p+"/search"))

    async def test_negotiated_presence_and_receipt(self):
        import time
        from unittest.mock import AsyncMock
        cid="acc_test1"
        ws=AsyncMock()
        self.connections[cid]["ws"]=ws
        await self.service.capture(cid,"Hello",email="ci@example.test")
        self.assertFalse(await self.service.control(cid,ws,"Hello"))
        self.assertTrue(await self.service.control(cid,ws,"SYSTEM_OP_TYPING:1"))
        self.assertFalse(self.service.presence(cid)["typing"])
        await self.service.control(cid,ws,"SYSTEM_OP_HELLO:1")
        await self.service.control(cid,ws,"SYSTEM_OP_CONTEXT:Europe/Moscow|ru-RU")
        await self.service.control(cid,ws,"SYSTEM_OP_TYPING:1")
        self.assertTrue(self.service.presence(cid)["typing"])
        self.assertEqual(self.service.presence(cid)["timezone"],"Europe/Moscow")
        await self.service.control(cid,ws,"SYSTEM_OP_TYPING:0")
        self.assertFalse(self.service.presence(cid)["typing"])
        p="/api/admin/dialogs"
        result=(await self.client.post(p+"/send",json={"client_id":cid,"body":"Answer","request_id":str(uuid.uuid4())})).json()
        ident=result["id"]
        self.connections[cid]["operator_receipts"]={ident:("valid_token",time.monotonic()+100)}
        await self.service.control(cid,AsyncMock(),f"SYSTEM_OP_READ:{ident}:valid_token")
        await self.service.control(cid,ws,f"SYSTEM_OP_READ:{ident}:wrong")
        detail=(await self.client.get(p+"/detail",params={"client_id":cid})).json()
        self.assertEqual(detail["receipts"],[])
        await self.service.control(cid,ws,f"SYSTEM_OP_READ:{ident}:valid_token")
        detail=(await self.client.get(p+"/detail",params={"client_id":cid})).json()
        self.assertEqual(detail["receipts"][0]["id"],ident)
        self.assertIsNotNone(detail["items"][-1]["read_at"])
        self.assertNotIn(ident,self.connections[cid]["operator_receipts"])
        self.assertEqual([x["text"] for x in detail["items"]],["Hello","Answer"])

    async def test_single_use_rating(self):
        from unittest.mock import AsyncMock
        cid="acc_test1"
        ws=AsyncMock()
        self.connections[cid].update({"ws":ws,"operator_v1":True})
        await self.service.capture(cid,"question",email="ci@example.test")
        await self.service.invite_rating(cid,ws)
        await self.service.invite_rating(cid,ws)
        ws.send_text.assert_awaited_once()
        token=ws.send_text.await_args.args[0].split(":",1)[1]
        p="/api/support/operator-rating"
        self.assertEqual((await self.client.post(p,json={"token":token,"score":6})).status_code,400)
        self.assertEqual((await self.client.post(p,json={"token":"X"*43,"score":5})).status_code,409)
        self.assertTrue((await self.client.post(p,json={"token":token,"score":5})).json()["ok"])
        self.assertTrue((await self.client.post(p,json={"token":token,"score":5})).json()["ok"])
        self.assertEqual((await self.client.post(p,json={"token":token,"score":1})).status_code,409)
        metrics=(await self.client.get("/api/admin/dialogs/metrics")).json()
        self.assertEqual(metrics["feedback"],{"count":1,"average":5.0})
        detail=(await self.client.get("/api/admin/dialogs/detail",params={"client_id":cid})).json()
        self.assertEqual(detail["rating"]["score"],5)

    async def test_geo_persists_coarse_values_only(self):
        cid="acc_test1"
        await self.service.capture(cid,"geo question",email="ci@example.test",geo={"country":"Россия","city":"Москва","country_code":"RU"})
        await self.service.capture(cid,"second question",email="ci@example.test")
        result=(await self.client.get("/api/admin/dialogs/detail",params={"client_id":cid})).json()
        self.assertEqual(result["geo"]["country"],"Россия")
        self.assertEqual(result["geo"]["city"],"Москва")
        self.assertEqual(result["geo"]["source"],"db-ip")
        self.assertNotIn("ip",result["geo"])
        await self.service.capture("user_test1","guest")
        result=(await self.client.get("/api/admin/dialogs/detail",params={"client_id":"user_test1"})).json()
        self.assertIsNone(result["geo"])
