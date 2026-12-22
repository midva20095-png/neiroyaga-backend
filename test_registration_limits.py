"""Регистрация, подтверждение почты и лимиты кодов. Только локальная база."""
import asyncio
import json
import os

from starlette.requests import Request

DSN = os.environ.get("REG_TEST_DSN") or "postgresql:///ny_reg_audit?host=/var/run/postgresql"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ["DATABASE_URL"] = DSN
os.environ["APP_SECRET"] = "isolated-reg-secret"
os.environ["SITE_SESSION_REVOCATION"] = "0"
os.environ["REQUIRE_TOKEN"] = "1"
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ.pop("TG_BOT_TOKEN", None)

import main


async def make_request(path, body=None, token=None, ip="203.0.113.10"):
    payload = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"x-forwarded-for", ip.encode())]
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


def body_of(result):
    if hasattr(result, "body"):
        return json.loads(result.body)
    return result


NOTES = []
MAILS = []


async def reset():
    NOTES.clear()
    MAILS.clear()
    async with main.db_pool.acquire() as con:
        await con.execute(
            "TRUNCATE users, pending_registrations, registration_hits, code_attempt_limits, "
            "promo_codes, promo_uses, gift_certs, referrals, payments, transactions CASCADE")
        await con.execute("DELETE FROM settings WHERE key='new_client_alert_at'")
        await con.execute("INSERT INTO settings(key, value) VALUES('migrated','1') ON CONFLICT (key) DO UPDATE SET value='1'")
    main.DB_MIGRATED = True


async def login(email, password="pass-ok1"):
    return body_of(await main.authenticate_user(await make_request("/api/auth", {"email": email, "password": password})))


async def confirm_and_login(email, password="pass-ok1", ip="203.0.113.10"):
    registered = body_of(await main.auth_register(await make_request(
        "/api/auth/register", {"email": email, "password": password}, ip=ip)))
    assert registered.get("ok"), registered
    token = MAILS[-1][2].split("confirm=", 1)[1].split('"', 1)[0]
    confirmed = body_of(await main.auth_confirm(await make_request("/api/auth/confirm", {"token": token})))
    assert confirmed.get("ok"), confirmed
    logged = await login(email, password)
    assert logged.get("success"), logged
    return logged["token"], token


async def run():
    main.tg_notify = lambda text: NOTES.append(text)
    main._script_mail = lambda to, subject, html: MAILS.append((to, subject, html)) or True
    assert await main._open_database()
    main.DB_MIGRATED = True

    await reset()
    result = await login("fresh@example.invalid")
    assert not result.get("success")
    assert await main.db_pool.fetchval("SELECT 1 FROM users WHERE email='fresh@example.invalid'") is None
    assert NOTES == []
    print("PASS login does not create account")

    await reset()
    registered = body_of(await main.auth_register(await make_request(
        "/api/auth/register", {"email": "wait@example.invalid", "password": "pass-ok1"})))
    assert registered.get("ok"), registered
    assert await main.db_pool.fetchval("SELECT 1 FROM users WHERE email='wait@example.invalid'") is None
    assert await main.db_pool.fetchval("SELECT COUNT(*) FROM pending_registrations") == 1
    assert NOTES == []
    assert not (await login("wait@example.invalid")).get("success")
    token = MAILS[-1][2].split("confirm=", 1)[1].split('"', 1)[0]
    confirmed = body_of(await main.auth_confirm(await make_request("/api/auth/confirm", {"token": token})))
    assert confirmed.get("ok"), confirmed
    again = body_of(await main.auth_confirm(await make_request("/api/auth/confirm", {"token": token})))
    assert not again.get("ok")
    assert (await login("wait@example.invalid")).get("success")
    assert NOTES == ["🆕 Новый клиент: wait@example.invalid"]
    print("PASS register waits for confirmation")

    await reset()
    main._script_mail = lambda to, subject, html: False
    failed = body_of(await main.auth_register(await make_request(
        "/api/auth/register", {"email": "nomail@example.invalid", "password": "pass-ok1"})))
    assert not failed.get("ok")
    assert await main.db_pool.fetchval("SELECT COUNT(*) FROM pending_registrations") == 0
    assert await main.db_pool.fetchval("SELECT 1 FROM users WHERE email='nomail@example.invalid'") is None
    main._script_mail = lambda to, subject, html: MAILS.append((to, subject, html)) or True
    print("PASS failed mail leaves no account")

    await reset()
    first = body_of(await main.auth_register(await make_request(
        "/api/auth/register", {"email": "rate@example.invalid", "password": "pass-ok1"}, ip="198.51.100.4")))
    second = body_of(await main.auth_register(await make_request(
        "/api/auth/register", {"email": "rate@example.invalid", "password": "pass-ok1"}, ip="198.51.100.4")))
    assert first.get("ok") and not second.get("ok")
    created = 0
    for i in range(12):
        item = body_of(await main.auth_register(await make_request(
            "/api/auth/register", {"email": f"ip{i}@example.invalid", "password": "pass-ok1"}, ip="198.51.100.9")))
        created += int(bool(item.get("ok")))
    assert created == 10, created
    assert await main.db_pool.fetchval("SELECT COUNT(*) FROM users") == 0
    print("PASS registration rate limit")

    await reset()
    code_token, _ = await confirm_and_login("codes@example.invalid")
    for _ in range(10):
        bad = body_of(await main.promo_apply(await make_request(
            "/api/promo/apply", {"email": "codes@example.invalid", "code": "NOPE"}, token=code_token)))
        assert not bad.get("ok")
    blocked = body_of(await main.promo_apply(await make_request(
        "/api/promo/apply", {"email": "codes@example.invalid", "code": "NOPE"}, token=code_token)))
    assert blocked.get("error") == "Слишком много попыток. Попробуйте завтра"
    stored = await main.db_pool.fetchval(
        "SELECT fails FROM code_attempt_limits WHERE scope='promo' AND subject='codes@example.invalid'")
    assert stored >= 10
    await main.db_pool.execute(
        "INSERT INTO users(email, password_hash) VALUES('inviter@example.invalid', $1)", main.hash_password("pass"))
    async with main.db_pool.acquire() as con:
        ref_code = await main._ensure_ref_code(con, "inviter@example.invalid")
    applied = body_of(await main.referral_apply(await make_request(
        "/api/referral/apply", {"email": "codes@example.invalid", "code": ref_code}, token=code_token)))
    assert applied.get("ok"), applied
    repeated = body_of(await main.referral_apply(await make_request(
        "/api/referral/apply", {"email": "codes@example.invalid", "code": ref_code}, token=code_token)))
    assert repeated.get("error") == "Код друга уже введён"
    other, _ = await confirm_and_login("tryref@example.invalid", ip="203.0.113.20")
    for _ in range(10):
        bad_ref = body_of(await main.referral_apply(await make_request(
            "/api/referral/apply", {"email": "tryref@example.invalid", "code": "YAGA-ZZZZZZ"}, token=other)))
        assert not bad_ref.get("ok")
    blocked_ref = body_of(await main.referral_apply(await make_request(
        "/api/referral/apply", {"email": "tryref@example.invalid", "code": "YAGA-ZZZZZZ"}, token=other)))
    assert blocked_ref.get("error") == "Слишком много попыток. Попробуйте завтра"
    print("PASS promo and referral limits stored")

    await reset()
    token_a, _ = await confirm_and_login("one@example.invalid", ip="203.0.113.31")
    token_b, _ = await confirm_and_login("two@example.invalid", ip="203.0.113.32")
    await main.db_pool.execute(
        "INSERT INTO promo_codes(code, kind, value, max_uses, used, active) VALUES('ONCE','credits',5,1,0,TRUE)")
    first_promo, second_promo = await asyncio.gather(
        main.promo_apply(await make_request("/api/promo/apply", {"email": "one@example.invalid", "code": "ONCE"}, token=token_a)),
        main.promo_apply(await make_request("/api/promo/apply", {"email": "two@example.invalid", "code": "ONCE"}, token=token_b)),
    )
    assert sorted([bool(body_of(first_promo).get("ok")), bool(body_of(second_promo).get("ok"))]) == [False, True]
    assert await main.db_pool.fetchval("SELECT used FROM promo_codes WHERE code='ONCE'") == 1
    await main.db_pool.execute(
        "INSERT INTO gift_certs(code, buyer, rub, credits) VALUES('GIFT-AAAA-BBBB','buyer@example.invalid',100,100)")
    gift_a, gift_b = await asyncio.gather(
        main.promo_apply(await make_request("/api/promo/apply", {"email": "one@example.invalid", "code": "GIFT-AAAA-BBBB"}, token=token_a)),
        main.promo_apply(await make_request("/api/promo/apply", {"email": "two@example.invalid", "code": "GIFT-AAAA-BBBB"}, token=token_b)),
    )
    assert sorted([bool(body_of(gift_a).get("ok")), bool(body_of(gift_b).get("ok"))]) == [False, True]
    assert await main.db_pool.fetchval("SELECT COUNT(*) FROM gift_certs WHERE used_by IS NOT NULL") == 1
    print("PASS promo and certificate redeem once")

    await reset()
    for i in range(21):
        await main.db_pool.execute(
            "INSERT INTO users(email, password_hash, created_at) VALUES($1,$2, now())",
            f"old{i}@example.invalid", main.hash_password("pass"))
    await main._notify_new_client("extra@example.invalid")
    assert len(NOTES) == 1 and "больше 20" in NOTES[0]
    await main._notify_new_client("extra2@example.invalid")
    assert len(NOTES) == 1
    print("PASS new client notifications capped")

    await main.db_pool.close()
    print("REGISTRATION LIMITS PASS")


if __name__ == "__main__":
    asyncio.run(run())
