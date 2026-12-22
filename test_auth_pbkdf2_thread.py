"""PBKDF2 входа не должен останавливать цикл событий. Только локальная база."""
import ast
import asyncio
import json
import os
import time
from pathlib import Path

from starlette.requests import Request

DSN = os.environ.get("AUTH_THREAD_DSN") or "postgresql:///ny_reg_audit?host=/var/run/postgresql"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ["DATABASE_URL"] = DSN
os.environ["APP_SECRET"] = "isolated-auth-thread-secret"
os.environ["SITE_SESSION_REVOCATION"] = "0"
os.environ["REQUIRE_TOKEN"] = "1"
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ.pop("TG_BOT_TOKEN", None)

import main


EMAIL = "pbkdf2-thread@example.invalid"
PASSWORD = "pass"


def _call_sites():
    tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else ""
        if name in {"hash_password", "check_password"}:
            sites.append((name, node.lineno, False))
        if isinstance(func, ast.Attribute) and func.attr == "to_thread" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Name) and first.id in {"hash_password", "check_password"}:
                sites.append((first.id, node.lineno, True))
    return sites


def body_of(result):
    if hasattr(result, "body"):
        return json.loads(result.body)
    return result


async def make_request(path, body=None, token=None):
    payload = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", ("Bearer " + token).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "headers": headers, "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8000),
    }

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request(scope, receive)


async def ticks_during(coro):
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    started = time.perf_counter()
    result = await coro
    elapsed = time.perf_counter() - started
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return result, ticks, elapsed


async def run():
    direct = [(name, line) for name, line, threaded in _call_sites() if not threaded]
    threaded = [(name, line) for name, line, threaded in _call_sites() if threaded]
    if direct:
        raise SystemExit(f"PBKDF2 всё ещё вызывается в цикле событий: {direct}")
    if len(threaded) < 7:
        raise SystemExit(f"ожидались вызовы PBKDF2 через to_thread, найдено: {threaded}")

    if not await main._open_database():
        raise SystemExit("локальная база не открылась")
    main.DB_MIGRATED = True
    try:
        async with main.db_pool.acquire() as con:
            await con.execute("DELETE FROM users WHERE email=$1", EMAIL)
            await con.execute(
                "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,0)",
                EMAIL, main.hash_password(PASSWORD))

        ok, ticks, elapsed = await ticks_during(main.db_auth(EMAIL, PASSWORD))
        if not ok.get("success"):
            raise SystemExit(f"верный пароль отклонён: {ok}")
        if ticks < 2:
            raise SystemExit(f"вход остановил цикл событий: ticks={ticks}, elapsed={elapsed:.3f}")

        bad = await main.db_auth(EMAIL, "wrong-pass")
        if bad.get("success") or bad.get("error") != "Неверный пароль":
            raise SystemExit(f"неверный пароль обработан иначе: {bad}")

        missing = await main.db_auth("missing-pbkdf2@example.invalid", PASSWORD)
        if missing.get("success") or missing.get("error") != "Неверный пароль":
            raise SystemExit(f"неизвестная почта обработана иначе: {missing}")

        issued = await main.attach_login_token(EMAIL, dict(ok))
        changed = body_of(await main.change_password(await make_request(
            "/api/account/password",
            {"email": EMAIL, "old": PASSWORD, "new": "pass-new1"},
            token=issued.get("token"),
        )))
        if not changed.get("ok"):
            raise SystemExit(f"смена пароля не прошла: {changed}")
        after = await main.db_auth(EMAIL, "pass-new1")
        if not after.get("success"):
            raise SystemExit(f"вход после смены пароля не прошёл: {after}")
        print(f"ok ticks={ticks} elapsed={elapsed:.3f} threaded={len(threaded)}")
    finally:
        if main.db_pool is not None:
            async with main.db_pool.acquire() as con:
                await con.execute("DELETE FROM users WHERE email=$1", EMAIL)
            await main.db_pool.close()


if __name__ == "__main__":
    asyncio.run(run())
