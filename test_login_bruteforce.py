"""Счётчики перебора входа и смены пароля. Только локальная база."""
import asyncio
import json
import os

from starlette.requests import Request

DSN = os.environ.get("LOGIN_LOCK_DSN") or "postgresql:///ny_reg_audit?host=/var/run/postgresql"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ["DATABASE_URL"] = DSN
os.environ["APP_SECRET"] = "isolated-login-lock-secret"
os.environ["SITE_SESSION_REVOCATION"] = "0"
os.environ["REQUIRE_TOKEN"] = "1"
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ.pop("TG_BOT_TOKEN", None)

import main


EMAIL = "login-lock@example.invalid"
PASSWORD = "pass-ok"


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


async def login(password):
    return body_of(await main.authenticate_user(await make_request(
        "/api/auth", {"email": EMAIL, "password": password})))


async def change(token, old, new="pass-new"):
    return body_of(await main.change_password(await make_request(
        "/api/account/password", {"email": EMAIL, "old": old, "new": new}, token=token)))


async def run():
    if not await main._open_database():
        raise SystemExit("локальная база не открылась")
    main.DB_MIGRATED = True
    try:
        async with main.db_pool.acquire() as con:
            await con.execute("DELETE FROM users WHERE email=$1", EMAIL)
            await con.execute("DELETE FROM login_attempt_limits WHERE subject=$1", EMAIL)
            await con.execute(
                "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,0)",
                EMAIL, main.hash_password(PASSWORD))

        for _ in range(main.LOGIN_MAX_FAILS):
            bad = await login("wrong-pass")
            if bad.get("success") or bad.get("error") != "Неверный пароль":
                raise SystemExit(f"неверный вход обработан иначе: {bad}")
        locked = await login(PASSWORD)
        if locked.get("success") or locked.get("error") != main.LOGIN_LOCK_ERROR:
            raise SystemExit(f"верный пароль не закрыт после лимита: {locked}")

        stored = await main.db_pool.fetchval(
            "SELECT fails FROM login_attempt_limits WHERE scope='login' AND subject=$1", EMAIL)
        if int(stored or 0) < main.LOGIN_MAX_FAILS:
            raise SystemExit(f"счётчик входа не записан в базу: {stored}")

        await main.db_pool.close()
        main.db_pool = None
        if not await main._open_database():
            raise SystemExit("повторное открытие базы не удалось")
        main.DB_MIGRATED = True
        still_locked = await login(PASSWORD)
        if still_locked.get("success") or still_locked.get("error") != main.LOGIN_LOCK_ERROR:
            raise SystemExit(f"перезапуск снял блокировку входа: {still_locked}")

        await main._login_attempt_clear("login", EMAIL)
        opened = await login(PASSWORD)
        if not opened.get("success") or not opened.get("token"):
            raise SystemExit(f"вход после снятия блокировки не прошёл: {opened}")
        token = opened["token"]

        for _ in range(main.LOGIN_MAX_FAILS):
            bad_change = await change(token, "wrong-old")
            if bad_change.get("ok") or bad_change.get("error") != "Текущий пароль неверный":
                raise SystemExit(f"неверная смена пароля обработана иначе: {bad_change}")
        locked_change = await change(token, PASSWORD)
        if locked_change.get("ok") or locked_change.get("error") != main.LOGIN_LOCK_ERROR:
            raise SystemExit(f"смена пароля не закрыта после лимита: {locked_change}")
        current = await login(PASSWORD)
        if not current.get("success"):
            raise SystemExit("лимит смены пароля закрыл вход")

        await main._login_attempt_clear("change", EMAIL)
        changed = await change(token, PASSWORD, "pass-new")
        if not changed.get("ok"):
            raise SystemExit(f"смена пароля после снятия блокировки не прошла: {changed}")
        after = await login("pass-new")
        if not after.get("success"):
            raise SystemExit(f"вход с новым паролем не прошёл: {after}")
        print("LOGIN BRUTEFORCE PASS")
    finally:
        if main.db_pool is not None:
            async with main.db_pool.acquire() as con:
                await con.execute("DELETE FROM users WHERE email=$1", EMAIL)
                await con.execute("DELETE FROM login_attempt_limits WHERE subject=$1", EMAIL)
            await main.db_pool.close()


if __name__ == "__main__":
    asyncio.run(run())
