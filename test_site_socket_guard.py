import asyncio
import unittest
from types import SimpleNamespace
from site_socket_guard import ActiveSocketGuard, bind_socket, close_connections


class ActiveSocketGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.active = set()
        self.revoked = set()
        self.tasks = []
        self.claims_a = SimpleNamespace(fingerprint="a")
        self.claims_b = SimpleNamespace(fingerprint="b")

    async def asyncTearDown(self):
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def start(self, claims):
        sent = []
        ready = asyncio.Event()
        resume = asyncio.Event()
        outcome = []
        async def send(event):
            sent.append(event)
        async def receive():
            await resume.wait()
            return {"type": "websocket.receive", "text": "fixture"}
        async def verify(value):
            return value.fingerprint not in self.revoked
        async def endpoint(scope, recv, emit):
            await emit({"type": "websocket.accept"})
            self.assertTrue(bind_socket(SimpleNamespace(scope=scope), claims))
            ready.set()
            await resume.wait()
            outcome.append("generation finished")
            try:
                await emit({"type": "websocket.send", "text": "private reply"})
            except OSError:
                outcome.append("reply blocked")
            outcome.append((await recv())["type"])
        guard = ActiveSocketGuard(endpoint, active=self.active, verify=verify)
        task = asyncio.create_task(guard({"type": "websocket"}, receive, send))
        self.tasks.append(task)
        await asyncio.wait_for(ready.wait(), 1)
        return sent, resume, outcome, task

    async def test_logout_closes_only_matching_socket_without_cancelling_job(self):
        a, resume_a, result_a, task_a = await self.start(self.claims_a)
        b, resume_b, result_b, task_b = await self.start(self.claims_b)
        self.revoked.add("a")
        await close_connections(self.active, {"a"})
        self.assertEqual(a[-1], {"type": "websocket.close", "code": 4401})
        self.assertEqual(b[-1], {"type": "websocket.accept"})
        self.assertFalse(task_a.done())
        resume_a.set()
        resume_b.set()
        await asyncio.gather(task_a, task_b)
        self.assertEqual(result_a, ["generation finished", "reply blocked", "websocket.disconnect"])
        self.assertEqual(result_b, ["generation finished", "websocket.receive"])
        self.assertEqual(b[-1]["text"], "private reply")
        self.assertFalse(self.active)

    async def test_outbound_guard_blocks_revocation_from_another_container(self):
        sent, resume, result, task = await self.start(self.claims_a)
        self.revoked.add("a")
        resume.set()
        await task
        self.assertEqual(sent[-1], {"type": "websocket.close", "code": 4401})
        self.assertEqual(result, ["generation finished", "reply blocked", "websocket.disconnect"])
        self.assertFalse(self.active)
