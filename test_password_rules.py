"""Единые правила пароля и PBKDF2 600000. Только локальная база."""
import asyncio
import hashlib
import json
import os
import secrets

from starlette.requests import Request

DSN = os.environ.get("PASSWORD_RULES_DSN") or "postgresql:///ny_reg_audit?host=/var/run/postgresql"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ["DATABASE_URL"] = DSN
os.environ["APP_SECRET"] = "isolated-password-rules-secret"
os.environ["SITE_SESSION_REVOCATION"] = "0"
os.environ["REQUIRE_TOKEN"] = "1"
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ.pop("TG_BOT_TOKEN", None)

import main


EMAIL = "password-rules@example.invalid"
OLD_PASSWORD = "oldpass"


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


def legacy_hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    return f"pbkdf2$200000${salt}${digest}"


async def run():
    if main.PASSWORD_MIN_LEN != 8 or main.PASSWORD_MAX_LEN != 128 or main.PASSWORD_ITERS != 600_000:
        raise SystemExit("правила пароля отличаются от согласованных пределов")
    fresh = main.hash_password("new-pass")
    if fresh.split("$")[1] != "600000" or not main.check_password("new-pass", fresh):
        raise SystemExit(f"новый хеш собран неверно: {fresh.split('$')[1]}")
    if not main.check_password(OLD_PASSWORD, legacy_hash(OLD_PASSWORD)):
        raise SystemExit("старый хеш 200000 больше не проверяется")

    if not await main._open_database():
        raise SystemExit("локальная база не открылась")
    main.DB_MIGRATED = True
    mails = []
    main._script_mail = lambda to, subject, html: mails.append((to, subject, html)) or True
    try:
        short = body_of(await main.auth_register(await make_request(
            "/api/auth/register", {"email": "short-pass@example.invalid", "password": "1234567"})))
        if short.get("ok") or "8" not in str(short.get("error")):
            raise SystemExit(f"короткий пароль регистрации принят: {short}")
        long = body_of(await main.auth_register(await make_request(
            "/api/auth/register", {"email": "long-pass@example.invalid", "password": "a" * 129})))
        if long.get("ok") or "128" not in str(long.get("error")):
            raise SystemExit(f"длинный пароль регистрации принят: {long}")
        reset_short = body_of(await main.auth_reset(await make_request(
            "/api/auth/reset", {"token": "no-such-token", "password": "1234567"})))
        if reset_short.get("ok") or "8" not in str(reset_short.get("error")):
            raise SystemExit(f"короткий пароль сброса принят: {reset_short}")

        async with main.db_pool.acquire() as con:
            await con.execute("DELETE FROM users WHERE email=$1", EMAIL)
            await con.execute("DELETE FROM pending_registrations WHERE email=$1", EMAIL)
            await con.execute(
                "INSERT INTO users(email, password_hash, credits) VALUES($1,$2,0)",
                EMAIL, legacy_hash(OLD_PASSWORD))

        logged = body_of(await main.authenticate_user(await make_request(
            "/api/auth", {"email": EMAIL, "password": OLD_PASSWORD})))
        if not logged.get("success") or not logged.get("token"):
            raise SystemExit(f"вход со старым паролем не прошёл: {logged}")
        stored = await main.db_pool.fetchval("SELECT password_hash FROM users WHERE email=$1", EMAIL)
        if not stored or stored.split("$")[1] != "600000" or not main.check_password(OLD_PASSWORD, stored):
            raise SystemExit(f"после входа хеш не обновлён: {stored}")

        changed_short = body_of(await main.change_password(await make_request(
            "/api/account/password",
            {"email": EMAIL, "old": OLD_PASSWORD, "new": "1234567"},
            token=logged["token"],
        )))
        if changed_short.get("ok") or "8" not in str(changed_short.get("error")):
            raise SystemExit(f"короткий новый пароль принят: {changed_short}")
        changed = body_of(await main.change_password(await make_request(
            "/api/account/password",
            {"email": EMAIL, "old": OLD_PASSWORD, "new": "new-pass1"},
            token=logged["token"],
        )))
        if not changed.get("ok"):
            raise SystemExit(f"смена на пароль из 8 символов не прошла: {changed}")
        after = body_of(await main.authenticate_user(await make_request(
            "/api/auth", {"email": EMAIL, "password": "new-pass1"})))
        if not after.get("success"):
            raise SystemExit(f"вход с новым паролем не прошёл: {after}")

        registered = body_of(await main.auth_register(await make_request(
            "/api/auth/register", {"email": "ok-pass@example.invalid", "password": "register1"})))
        if not registered.get("ok"):
            raise SystemExit(f"регистрация с паролем из 8 символов не прошла: {registered}")
        pending = await main.db_pool.fetchval(
            "SELECT password_hash FROM pending_registrations WHERE email='ok-pass@example.invalid'")
        if not pending or pending.split("$")[1] != "600000":
            raise SystemExit(f"регистрация сохранила старый хеш: {pending}")
        print("PASSWORD RULES PASS")
    finally:
        if main.db_pool is not None:
            async with main.db_pool.acquire() as con:
                await con.execute("DELETE FROM users WHERE email=$1", EMAIL)
                await con.execute(
                    "DELETE FROM pending_registrations WHERE email IN ($1,$2,$3)",
                    EMAIL, "ok-pass@example.invalid", "short-pass@example.invalid")
            await main.db_pool.close()


if __name__ == "__main__":
    asyncio.run(run())
