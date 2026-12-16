"""Изолированные проверки возврата генераций. Рабочая база и поставщики не вызываются."""
import asyncio
import os
import time
import unittest
import uuid
from contextlib import asynccontextmanager

import asyncpg

os.environ["DATABASE_URL"] = ""
os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ.pop("YOOKASSA_SHOP_ID", None)
os.environ.pop("YOOKASSA_SECRET_KEY", None)
os.environ.pop("TG_BOT_TOKEN", None)
os.environ.pop("TG_ADMIN_CHAT", None)
os.environ.pop("GOOGLE_SCRIPT_URL", None)

import main


DSN = os.environ.get("GENERATION_TEST_DSN") or "postgresql:///genrefund?host=/var/run/postgresql&user=ubuntu"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")


class Down:
    def acquire(self):
        raise OSError("postgres unavailable")


class Pool:
    def __init__(self, con):
        self.con = con

    @asynccontextmanager
    async def acquire(self):
        yield self.con


class GenerationRefundPostgres(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.con = await asyncpg.connect(DSN, timeout=10, command_timeout=10)
        await self.con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        await self.con.execute(main.SCHEMA_SQL)
        self.pool = Pool(self.con)
        main.db_pool = self.pool
        main.DB_MIGRATED = True
        main.GOOGLE_SCRIPT_URL = None
        main.tg_notify = lambda text: None
        main._active_generations.clear()
        main._delivered_generations.clear()
        main._delivered_urls.clear()
        main._video_jobs.clear()
        self.kie_status = main._kie_status
        self.bh_status = main._bh_status
        self.create_music = main._bh_create_music
        self.create_image = main._bh_create_image
        self.bh_wait = main._bh_wait

    async def asyncTearDown(self):
        main._kie_status = self.kie_status
        main._bh_status = self.bh_status
        main._bh_create_music = self.create_music
        main._bh_create_image = self.create_image
        main._bh_wait = self.bh_wait
        main.db_pool = None
        main.DB_MIGRATED = False
        main._active_generations.clear()
        main._delivered_generations.clear()
        main._delivered_urls.clear()
        main._video_jobs.clear()
        await self.con.close()

    def restart(self):
        main._active_generations.clear()
        main._delivered_generations.clear()
        main._delivered_urls.clear()
        main._video_jobs.clear()

    async def user(self, email, credits=100):
        await self.con.execute(
            "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,$3)",
            email, "isolated", credits)

    async def balance(self, email):
        return await self.con.fetchval("SELECT credits FROM users WHERE email=$1", email)

    async def hold(self, generation_id):
        return await self.con.fetchrow(
            "SELECT status, provider, provider_ref, kind FROM generation_holds WHERE id=$1", generation_id)

    async def refunds(self, email):
        return await self.con.fetchval(
            "SELECT COUNT(*) FROM transactions WHERE email=$1 AND kind='refund' "
            "AND note='Возврат за неудачную генерацию'", email)

    async def charge(self, email, cost, kind, provider="sync", model="", wait_seconds=180, category=None):
        generation_id = uuid.uuid4().hex
        result = await main.db_deduct(email, cost, "тест генерации", category or kind, {
            "id": generation_id, "kind": kind, "provider": provider, "model": model, "wait_seconds": wait_seconds,
        })
        if not result.get("success"):
            raise AssertionError(result)
        return generation_id

    async def test_text_survives_restart_and_refunds_once(self):
        email = "text@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 10, "chat", model="flash")
        await main._hold_generation(generation_id)
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 90)
        self.assertEqual((await self.hold(generation_id))["status"], "open")
        self.restart()
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual((await self.hold(generation_id))["status"], "refunded")
        self.assertEqual(await self.refunds(email), 1)
        again, confirmed = await main.refund_credits(email, 10, 100, "chat", generation_id, "повтор")
        await main.reconcile_paid_generations()
        self.assertEqual(again, 100)
        self.assertTrue(confirmed)
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual(await self.refunds(email), 1)

    async def test_image_fail_status_refunds_once_after_restart(self):
        email = "image@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 6, "image", "kie", "kie-flux", 180)
        await main.generation_ledger.save_ref(self.pool, generation_id, "kie-task-1")
        main._kie_status = lambda task_id: {"state": "fail", "urls": [], "fail": "модель отклонила"}
        self.restart()
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual((await self.hold(generation_id))["status"], "refunded")
        self.assertEqual(await self.refunds(email), 1)
        job = main._video_jobs[generation_id]
        self.assertEqual(job["status"], "error")
        self.assertIn("Картинка", job["error"])
        self.assertIn("Кредиты вернула.", job["error"])
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual(await self.refunds(email), 1)

    async def test_video_success_is_kept_across_restart(self):
        email = "video@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 30, "video", "bratukha", "veo-3-1-lite", 900)
        await main.generation_ledger.save_ref(self.pool, generation_id, "bh-op-1")
        main._bh_status = lambda op_id: {"status": "completed", "result": {"url": "https://cdn.example/clip.mp4"}}
        self.restart()
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 70)
        row = await self.hold(generation_id)
        self.assertEqual(row["status"], "done")
        self.assertEqual(await self.refunds(email), 0)
        job = main._video_jobs[generation_id]
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["url"], "https://cdn.example/clip.mp4")
        balance, confirmed = await main.refund_credits(email, 30, 70, "video", generation_id, "уже готово")
        self.assertEqual(balance, 70)
        self.assertFalse(confirmed)
        self.assertEqual(await self.balance(email), 70)

    async def test_audio_failure_says_music_and_refunds_once(self):
        email = "audio@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 30, "audio", "bratukha", "suno", 480)
        await main._hold_generation(generation_id)
        main._video_jobs[generation_id] = {
            "email": email, "model": "suno", "prompt": "тест", "cost": 30, "balance": 70,
            "status": "running", "created": 0, "chat": "", "progress": 1,
        }
        main._bh_create_music = lambda prompt, quality: (_ for _ in ()).throw(RuntimeError("очередь переполнена"))
        await main._video_worker(generation_id)
        job = main._video_jobs[generation_id]
        self.assertEqual(job["status"], "error")
        self.assertIn("Музыка не получилась", job["error"])
        self.assertNotIn("Музыка не получилось", job["error"])
        self.assertNotIn("Видео", job["error"])
        self.assertIn("Кредиты вернула.", job["error"])
        self.assertNotIn("Кредиты пока не вернулись", job["error"])
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual((await self.hold(generation_id))["status"], "refunded")
        self.assertEqual(await self.refunds(email), 1)
        self.restart()
        main._bh_status = lambda op_id: {"status": "failed"}
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual(await self.refunds(email), 1)

    async def test_provider_busy_and_expired_wait(self):
        email = "busy@example.invalid"
        await self.user(email)
        busy_id = await self.charge(email, 30, "video", "bratukha", "veo-3-1-lite", 900)
        await main.generation_ledger.save_ref(self.pool, busy_id, "bh-busy")
        main._bh_status = lambda op_id: {"status": "busy"} if op_id == "bh-busy" else {"status": "processing"}
        self.restart()
        await main.reconcile_paid_generations()
        self.assertEqual(await self.balance(email), 70)
        self.assertEqual((await self.hold(busy_id))["status"], "open")
        self.assertEqual(main._video_jobs[busy_id]["status"], "running")
        expired_id = await self.charge(email, 30, "audio", "bratukha", "suno", 60)
        await main.generation_ledger.save_ref(self.pool, expired_id, "bh-late")
        await self.con.execute(
            "UPDATE generation_holds SET created_at=now() - interval '2 hours' WHERE id=$1", expired_id)
        await main._hold_generation(expired_id)
        await main.reconcile_paid_generations()
        self.assertEqual((await self.hold(expired_id))["status"], "open")
        self.assertEqual(await self.balance(email), 40)
        await main._release_generation(expired_id)
        await main.reconcile_paid_generations()
        self.assertEqual((await self.hold(expired_id))["status"], "refunded")
        self.assertEqual(await self.balance(email), 70)
        self.assertEqual(await self.refunds(email), 1)
        job = main._video_jobs[expired_id]
        self.assertIn("Музыка не получилась", job["error"])
        self.assertNotIn("Музыка не получилось", job["error"])
        self.assertNotIn("Видео", job["error"])

    async def test_postgres_down_does_not_claim_refund(self):
        email = "down@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 10, "chat", model="flash")
        self.restart()
        main.db_pool = Down()
        balance, confirmed = await main.refund_credits(email, 10, 90, "chat", generation_id, "база легла")
        self.assertFalse(confirmed)
        self.assertEqual(balance, 90)
        self.assertNotIn("Кредиты вернула.", main.refund_phrase(confirmed))
        self.assertIn("не вернулись", main.refund_phrase(confirmed))
        self.assertEqual(await self.balance(email), 90)
        self.assertEqual((await self.hold(generation_id))["status"], "open")
        await main._reconcile_generations_safe()
        self.assertEqual(await self.balance(email), 90)
        main.db_pool = self.pool
        state = await main.generation_ledger.request_refund(self.pool, generation_id, "повтор после обрыва")
        self.assertEqual(state["status"], "refund_pending")
        main.db_pool = Down()
        balance, confirmed = await main.refund_credits(email, 10, 90, "chat", generation_id, "снова нет базы")
        self.assertFalse(confirmed)
        self.assertEqual(await self.balance(email), 90)
        self.assertEqual((await self.hold(generation_id))["status"], "refund_pending")
        self.assertEqual(await self.refunds(email), 0)
        main.db_pool = self.pool
        await main._reconcile_generations_safe()
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual((await self.hold(generation_id))["status"], "refunded")
        self.assertEqual(await self.refunds(email), 1)
        await main._reconcile_generations_safe()
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual(await self.refunds(email), 1)

    async def test_unconfirmed_done_is_retried_and_then_forgotten(self):
        email = "done@example.invalid"
        await self.user(email)
        original = main.generation_ledger.mark_done
        calls = {"n": 0}

        async def fail_once(pool, hold_id, urls=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("postgres unavailable")
            return await original(pool, hold_id, urls)

        main.generation_ledger.mark_done = fail_once
        asked = {"n": 0}

        def status(_op_id):
            asked["n"] += 1
            raise AssertionError("поставщика спрашивать не нужно")

        main._bh_status = status
        try:
            first = await self.charge(email, 30, "video", "bratukha", "veo-3-1-lite", 900)
            await main._finish_generation(first, ["https://cdn.example/kept.mp4"])
            self.assertIn(first, main._delivered_generations)
            self.assertEqual((await self.hold(first))["status"], "open")
            self.assertEqual(await self.balance(email), 70)
            main.generation_ledger.mark_done = original
            await main.reconcile_paid_generations()
            self.assertEqual(asked["n"], 0)
            self.assertEqual((await self.hold(first))["status"], "done")
            self.assertNotIn(first, main._delivered_generations)
            self.assertEqual(await self.balance(email), 70)
            self.assertEqual(await self.refunds(email), 0)
            for _ in range(3):
                other = await self.charge(email, 1, "chat", model="flash")
                await main._finish_generation(other)
            self.assertEqual(main._delivered_generations, set())
            self.assertEqual(main._delivered_urls, {})
            self.assertEqual(await self.balance(email), 67)
        finally:
            main.generation_ledger.mark_done = original

    async def test_done_status_survives_second_restart_for_owner_only(self):
        email = "owner@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 30, "video", "bratukha", "veo-3-1-lite", 900)
        saved = await main.generation_ledger.mark_done(self.pool, generation_id, ["https://cdn.example/clip.mp4"])
        self.assertTrue(saved)
        self.restart()
        self.restart()
        stranger = await main.video_status(generation_id, StatusRequest("stranger@example.invalid"))
        self.assertEqual(stranger["status"], "lost")
        self.assertNotIn(generation_id, main._video_jobs)
        self.assertNotIn("cdn.example", str(stranger))
        missing = await main.video_status("absent-job", StatusRequest(email))
        self.assertEqual(missing["status"], "lost")
        owner = await main.video_status(generation_id, StatusRequest("Owner@Example.invalid"))
        self.assertTrue(owner["ok"])
        self.assertEqual(owner["status"], "done")
        self.assertEqual(owner["url"], "https://cdn.example/clip.mp4")
        self.assertEqual(main._video_jobs[generation_id]["email"], email)
        self.restart()
        again = await main.video_status(generation_id, StatusRequest(email))
        self.assertEqual(again["status"], "done")
        self.assertEqual(again["url"], "https://cdn.example/clip.mp4")
        self.assertEqual(await self.balance(email), 70)

    async def test_nano_banana_retry_keeps_the_new_operation(self):
        email = "banana@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 6, "image", "bratukha", "nano-banana", 300)
        await main._hold_generation(generation_id)
        main._video_jobs[generation_id] = {
            "email": email, "model": "nano-banana", "prompt": "тест", "cost": 6, "balance": 94,
            "status": "running", "created": 0, "chat": "", "progress": 1, "aspect": "1:1",
        }
        created = []
        waited = []

        def create_image(*_args):
            op_id = f"op-{len(created) + 1}"
            created.append(op_id)
            return op_id

        async def wait(op_id, *_args):
            waited.append(op_id)
            if op_id == "op-1":
                raise RuntimeError("временный сбой")
            return "https://cdn.example/banana.png"

        main._bh_create_image = create_image
        main._bh_wait = wait
        remembered = main.remember_work
        main.remember_work = lambda *_args, **_kwargs: None
        try:
            await main._video_worker(generation_id)
        finally:
            main.remember_work = remembered
        row = await self.hold(generation_id)
        self.assertEqual(created, ["op-1", "op-2"])
        self.assertEqual(waited, ["op-1", "op-2"])
        self.assertEqual(row["provider_ref"], "op-2")
        self.assertEqual(row["status"], "done")
        self.assertEqual(main._video_jobs[generation_id]["status"], "done")
        self.assertEqual(await self.balance(email), 94)
        self.assertEqual(await self.refunds(email), 0)
        self.assertNotIn(generation_id, main._delivered_generations)

    async def test_unsaved_operation_is_not_waited(self):
        email = "unsaved@example.invalid"
        await self.user(email)
        generation_id = await self.charge(email, 6, "image", "bratukha", "nano-banana", 300)
        await main._hold_generation(generation_id)
        main._video_jobs[generation_id] = {
            "email": email, "model": "nano-banana", "prompt": "тест", "cost": 6, "balance": 94,
            "status": "running", "created": 0, "chat": "", "progress": 1,
        }
        created = []
        waited = []

        def create_image(*_args):
            created.append("op-lost")
            return "op-lost"

        async def wait(*_args):
            waited.append("waited")
            return "https://cdn.example/should-not.mp4"

        async def refuse(*_args):
            return False

        main._bh_create_image = create_image
        main._bh_wait = wait
        original = main.generation_ledger.save_ref
        main.generation_ledger.save_ref = refuse
        try:
            await main._video_worker(generation_id)
        finally:
            main.generation_ledger.save_ref = original
        self.assertEqual(created, ["op-lost"])
        self.assertEqual(waited, [])
        self.assertIsNone((await self.hold(generation_id))["provider_ref"])
        self.assertEqual((await self.hold(generation_id))["status"], "refunded")
        self.assertEqual(await self.balance(email), 100)
        self.assertEqual(await self.refunds(email), 1)
        self.assertIn("Картинка", main._video_jobs[generation_id]["error"])

    async def test_provider_result_survives_restart_during_postgres_outage(self):
        email = "outage@example.invalid"
        await self.user(email, 200)
        jobs = [
            ("video", "bratukha", "veo-3-1-lite", 30, "op-video"),
            ("image", "bratukha", "nano-banana", 6, "op-image"),
            ("audio", "bratukha", "suno", 30, "op-audio"),
        ]
        ids = {}
        for kind, provider, model, cost, ref in jobs:
            generation_id = await self.charge(email, cost, kind, provider, model, 900)
            saved = await main.generation_ledger.save_ref(self.pool, generation_id, ref)
            self.assertTrue(saved)
            ids[kind] = generation_id
        main._bh_status = lambda op_id: {"status": "completed", "result": {"url": f"https://cdn.example/{op_id}.bin"}}

        main.db_pool = Down()
        for kind, _provider, _model, _cost, ref in jobs:
            await main._finish_generation(ids[kind], [f"https://cdn.example/{ref}.bin"])
            self.assertIn(ids[kind], main._delivered_generations)
            self.assertEqual((await self.hold(ids[kind]))["status"], "open")
        self.assertEqual(await self.balance(email), 200 - 66)
        self.assertEqual(await self.refunds(email), 0)

        self.restart()
        main.db_pool = None
        await main.reconcile_paid_generations()
        for kind, _provider, _model, _cost, ref in jobs:
            self.assertEqual((await self.hold(ids[kind]))["status"], "open")
            seen = await main.video_status(ids[kind], StatusRequest(email))
            self.assertEqual(seen["status"], "lost")
        self.assertEqual(await self.balance(email), 134)
        self.assertEqual(await self.refunds(email), 0)

        main.db_pool = self.pool
        main.DB_MIGRATED = True
        await main.reconcile_paid_generations()
        for kind, _provider, _model, _cost, ref in jobs:
            row = await self.con.fetchrow(
                "SELECT status, result_urls FROM generation_holds WHERE id=$1", ids[kind])
            self.assertEqual(row["status"], "done")
            self.assertEqual(row["result_urls"], f"https://cdn.example/{ref}.bin")
            self.restart()
            main.db_pool = self.pool
            owner = await main.video_status(ids[kind], StatusRequest(email))
            stranger = await main.video_status(ids[kind], StatusRequest("stranger@example.invalid"))
            self.assertEqual(owner["status"], "done")
            self.assertEqual(owner["url"], f"https://cdn.example/{ref}.bin")
            self.assertEqual(stranger["status"], "lost")
            self.assertNotIn("cdn.example", str(stranger))
        self.assertEqual(await self.balance(email), 134)
        self.assertEqual(await self.refunds(email), 0)

    async def test_startup_reconnects_and_restores_paid_generation(self):
        from starlette.testclient import TestClient

        email = "startup@example.invalid"
        await self.user(email)
        await self.con.execute(
            "INSERT INTO settings(key, value) VALUES('migrated','1') "
            "ON CONFLICT (key) DO UPDATE SET value='1'")
        generation_id = await self.charge(email, 30, "video", "bratukha", "veo-3-1-lite", 900)
        self.assertTrue(await main.generation_ledger.save_ref(self.pool, generation_id, "op-startup"))
        saved = {
            "url": main.DATABASE_URL,
            "pool": main.db_pool,
            "migrated": main.DB_MIGRATED,
            "secret": main.APP_SECRET,
            "token": main.REQUIRE_TOKEN,
            "ready": main._SITE_READY,
            "retry": main._DB_CONNECT_RETRY_SEC,
            "create": main.asyncpg.create_pool,
            "status": main._bh_status,
        }
        gate = {"up": False}
        calls = {"fail": 0, "ok": 0}

        async def wrapped(*args, **kwargs):
            if not gate["up"]:
                calls["fail"] += 1
                raise ConnectionRefusedError("postgres unavailable")
            calls["ok"] += 1
            return await saved["create"](*args, **kwargs)

        def run():
            main.db_pool = None
            main.DB_MIGRATED = False
            main._db_services_started = False
            main._db_retry_task = None
            main.DATABASE_URL = DSN
            main.APP_SECRET = "isolated-reconnect"
            main._DB_CONNECT_RETRY_SEC = 1
            main.asyncpg.create_pool = wrapped
            main._bh_status = lambda op_id: {
                "status": "completed", "result": {"url": "https://cdn.example/startup.mp4"},
            }
            with TestClient(main.app) as client:
                down = client.get("/api/templates").json()
                self.assertFalse(down["ok"])
                self.assertIsNone(main.db_pool)
                retrying = main._db_retry_task is not None and not main._db_retry_task.done()
                time.sleep(1.5)
                self.assertIsNone(main.db_pool)
                self.assertGreaterEqual(calls["fail"], 2)
                gate["up"] = True
                deadline = time.time() + 8
                up = None
                while time.time() < deadline:
                    body = client.get("/api/templates").json()
                    if body.get("ok") is True and main.db_pool is not None and main.db_ready():
                        up = body
                        break
                    time.sleep(0.2)
                token = main.site_session.issue(email, main.APP_SECRET, 3600, generation=0)
                status = client.get(
                    f"/api/video/status/{generation_id}",
                    params={"email": email, "token": token},
                ).json()
                stranger = client.get(
                    f"/api/video/status/{generation_id}",
                    params={"email": "stranger@example.invalid", "token": token},
                ).json()
                time.sleep(1.2)
                loops = [
                    task.get_coro().__qualname__
                    for task in main._db_tasks
                    if not task.done() and task.get_coro() is not None
                    and task.get_coro().__qualname__ == "_generation_retry_loop"
                ]
                return {
                    "down": down,
                    "retrying": retrying,
                    "up": up,
                    "status": status,
                    "stranger": stranger,
                    "fails": calls["fail"],
                    "pools": calls["ok"],
                    "loops": len(loops),
                    "retry_done": main._db_retry_task is not None and main._db_retry_task.done(),
                }

        try:
            outcome = await asyncio.to_thread(run)
        finally:
            main.asyncpg.create_pool = saved["create"]
            main.DATABASE_URL = saved["url"]
            main.APP_SECRET = saved["secret"]
            main.REQUIRE_TOKEN = saved["token"]
            main._SITE_READY = saved["ready"]
            main._DB_CONNECT_RETRY_SEC = saved["retry"]
            main._bh_status = saved["status"]
            main.DB_MIGRATED = saved["migrated"]
            main.db_pool = saved["pool"]
            main._db_services_started = False
            main._db_retry_task = None
        self.assertTrue(outcome["retrying"])
        self.assertGreaterEqual(outcome["fails"], 2)
        self.assertEqual(outcome["pools"], 1)
        self.assertTrue(outcome["retry_done"])
        self.assertEqual(outcome["loops"], 1)
        self.assertIsNotNone(outcome["up"])
        self.assertEqual(outcome["status"]["status"], "done")
        self.assertEqual(outcome["status"]["url"], "https://cdn.example/startup.mp4")
        self.assertEqual(outcome["stranger"]["status"], "lost")
        self.assertNotIn("cdn.example", str(outcome["stranger"]))
        row = await self.con.fetchrow(
            "SELECT status, result_urls FROM generation_holds WHERE id=$1", generation_id)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["result_urls"], "https://cdn.example/startup.mp4")
        self.assertEqual(await self.balance(email), 70)
        self.assertEqual(await self.refunds(email), 0)

    async def test_music_error_grammar(self):
        music = main.generation_failure_line("audio", "очередь переполнена", True)
        picture = main.generation_failure_line("image", "очередь переполнена", True)
        self.assertIn("Музыка не получилась", music)
        self.assertNotIn("Музыка не получилось", music)
        self.assertIn("Картинка не получилось", picture)


class StatusRequest:
    def __init__(self, email):
        self.query_params = {"email": email}
        self.headers = {}


if __name__ == "__main__":
    unittest.main(verbosity=2)
