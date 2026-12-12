"""Admin CRM and financial ledger tests; only local CI PostgreSQL."""
import asyncio
import os
import unittest
import uuid
from decimal import Decimal

import asyncpg
from fastapi import FastAPI
import httpx

from admin_business import install, money, scenario, expense_data, crm_data


class Validation(unittest.TestCase):
    def test_money(self):
        self.assertEqual(money("12.30"),Decimal("12.30"))
        for invalid in ["NaN","Infinity","-1","0","1.001","100000001",None]:
            with self.assertRaises(ValueError):
                money(invalid)
        self.assertEqual(money("0",4,True),Decimal("0.0000"))

    def test_scenario(self):
        r=scenario(Decimal("4.00"),Decimal("0.50"),10)
        self.assertEqual(r["estimated_contribution_rub"],1.0)

    def test_crm_validation(self):
        for data in [{"stage":"bad","version":0},{"stage":"new","version":True},{"stage":"active","version":1,"notes":"x"*4001},{"stage":"active","version":1,"follow_up":"2026-02-30"}]:
            with self.assertRaises(ValueError):
                crm_data(data)


@unittest.skipUnless(os.getenv("ADMIN_CI_POSTGRES")=="1","CI database not enabled")
class BusinessIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=await asyncpg.create_pool("postgresql://admin_ci:admin_ci@127.0.0.1:5432/admin_ci",min_size=1,max_size=3)
        app=FastAPI()
        self.price_loaded=False
        async def load_models():
            self.price_loaded=True
        def models():
            if not self.price_loaded:
                raise AssertionError("prices must load before calculation")
            return [{"id":"sample","name":"Sample","source":"test","credits":10}]
        self.service=install(app,lambda r:r.headers.get("x-admin-token")=="ci",lambda:self.pool,models,load_models)
        await self.service.pool()
        async with self.pool.acquire() as con:
            await con.execute("""CREATE TABLE IF NOT EXISTS users(email TEXT PRIMARY KEY,nick TEXT);
            CREATE TABLE IF NOT EXISTS payments(payment_id TEXT PRIMARY KEY,email TEXT,amount_rub NUMERIC,created_at TIMESTAMPTZ);
            CREATE TABLE IF NOT EXISTS transactions(email TEXT,kind TEXT,delta INTEGER);
            TRUNCATE users,payments,transactions,admin_crm_v1,admin_expenses_v1,admin_model_cost_v1;
            INSERT INTO users VALUES('ci@example.test','CI');
            INSERT INTO payments VALUES('test','ci@example.test',100,'2026-12-13 00:00:00+03');
            INSERT INTO payments VALUES('old','ci@example.test',200,'2026-12-12 23:59:59+03');
            INSERT INTO transactions VALUES('ci@example.test','spend',-5),('ci@example.test','refund',2),('ci@example.test','admin',3);""")
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test",headers={"x-admin-token":"ci"})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.pool.close()

    async def test_crm_private_and_conflict(self):
        endpoint="/api/admin/crm"
        self.assertEqual((await self.client.get(endpoint,params={"email":"ci@example.test"},headers={"x-admin-token":"bad"})).status_code,401)
        first=(await self.client.get(endpoint,params={"email":"ci@example.test"})).json()
        self.assertEqual(first["profile"]["version"],0)
        self.assertEqual(first["stats"]["spent"],5)
        self.assertEqual(first["stats"]["refunded"],2)
        self.assertEqual(first["stats"]["payments"],2)
        payload={"email":"ci@example.test","stage":"followup","notes":"internal","follow_up":"2020-01-01","version":0}
        saved=await self.client.post(endpoint,json=payload)
        self.assertEqual(saved.status_code,200)
        self.assertEqual((await self.client.post(endpoint,json=payload)).status_code,409)
        payload.update(version=1,notes="updated")
        self.assertEqual((await self.client.post(endpoint,json=payload)).json()["profile"]["version"],2)
        tasks=(await self.client.get(endpoint+"/followups")).json()["items"]
        self.assertEqual(len(tasks),1)
        self.assertNotIn("notes",tasks[0])
        payload.update(version=2,stage="resolved")
        await self.client.post(endpoint,json=payload)
        self.assertEqual((await self.client.get(endpoint+"/followups")).json()["items"],[])

    async def test_expenses_idempotent_period_and_void(self):
        endpoint="/api/admin/expenses"
        ident=str(uuid.uuid4())
        data={"id":ident,"paid_on":"2026-12-13","category":"hosting","amount_rub":"12.50","description":"CI expense","source_ref":"invoice test"}
        for _ in range(2):
            self.assertTrue((await self.client.post(endpoint,json=data)).json()["ok"])
        self.assertEqual((await self.client.post(endpoint,json={**data,"amount_rub":"20.00"})).status_code,409)
        params={"start":"2026-12-13","end":"2026-12-13"}
        r=(await self.client.get(endpoint,params=params)).json()
        self.assertEqual(r["income_rub"],100)
        self.assertEqual(r["expense_rub"],12.5)
        self.assertEqual(r["recorded_difference_rub"],87.5)
        self.assertEqual(r["total"],1)
        self.assertTrue((await self.client.post(endpoint+"/void",json={"id":ident,"reason":"correction"})).json()["ok"])
        r=(await self.client.get(endpoint,params=params)).json()
        self.assertEqual(r["expense_rub"],0)
        self.assertTrue(r["items"][0]["voided"])
        self.assertEqual(r["items"][0]["void_reason"],"correction")

    async def test_model_cost_scenario_not_actual(self):
        endpoint="/api/admin/model-costs"
        first=(await self.client.get(endpoint)).json()["items"][0]
        self.assertIsNone(first["cost"])
        data={"id":"sample","cost_rub":"4.25","rub_per_credit":"0.50","basis":"example invoice"}
        self.assertTrue((await self.client.post(endpoint,json=data)).json()["ok"])
        self.assertEqual((await self.client.post(endpoint,json={**data,"id":"unknown"})).status_code,404)
        item=(await self.client.get(endpoint)).json()["items"][0]
        self.assertEqual(item["credits"],10)
        self.assertEqual(item["cost"]["estimated_contribution_rub"],0.75)
