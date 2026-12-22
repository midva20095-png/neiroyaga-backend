"""Клиентский адрес берётся из X-Real-IP. Только локальная база."""
import asyncio
import json
import os

from starlette.requests import Request

DSN = os.environ.get("CLIENT_IP_DSN") or "postgresql:///ny_reg_audit?host=/var/run/postgresql"
if any(mark in DSN.lower() for mark in ("railway", "rlwy.net", "amazonaws")):
    raise SystemExit("этот тест не подключается к рабочей базе")

os.environ["GEMINI_API_KEY"] = "isolated-not-used"
os.environ["DATABASE_URL"] = DSN
os.environ["APP_SECRET"] = "isolated-client-ip-secret"
os.environ["SITE_SESSION_REVOCATION"] = "0"
os.environ["REQUIRE_TOKEN"] = "1"
os.environ.pop("GOOGLE_SCRIPT_URL", None)
os.environ.pop("TG_BOT_TOKEN", None)

import main


def body_of(result):
    if hasattr(result, "body"):
        return json.loads(result.body)
    return result


async def make_request(path, body=None, headers=None, client=("127.0.0.1", 1234)):
    payload = b"" if body is None else json.dumps(body).encode()
    raw = [(b"content-type", b"application/json")]
    for key, value in (headers or {}).items():
        raw.append((key.lower().encode(), value.encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "headers": raw, "client": client,
        "server": ("127.0.0.1", 8000),
    }

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request(scope, receive)


async def run():
    chosen = main._client_ip(await make_request("/api/auth/forgot", headers={
        "x-real-ip": "203.0.113.8",
        "x-forwarded-for": "198.51.100.8",
    }))
    assert chosen == "203.0.113.8", chosen
    ignored = main._client_ip(await make_request("/api/auth/forgot", headers={
        "x-forwarded-for": "198.51.100.9",
    }))
    assert ignored == "127.0.0.1", ignored
    invalid = main._client_ip(await make_request("/api/auth/forgot", headers={
        "x-real-ip": "not-an-ip",
        "x-forwarded-for": "198.51.100.10",
    }))
    assert invalid == "127.0.0.1", invalid
    print("PASS client address prefers X-Real-IP")

    os.environ["SITE_GATEWAY_KEY"] = "g" * 32
    gateway = main._client_ip(await make_request("/api/auth/forgot", headers={
        "x-ny-gateway-key": "g" * 32,
        "x-ny-client-ip": "203.0.113.40",
        "x-real-ip": "198.51.100.40",
        "x-forwarded-for": "192.0.2.40",
    }))
    assert gateway == "203.0.113.40", gateway
    rejected = main._client_ip(await make_request("/api/auth/forgot", headers={
        "x-ny-gateway-key": "wrong-gateway-key-wrong-gateway",
        "x-ny-client-ip": "203.0.113.41",
        "x-real-ip": "198.51.100.41",
    }))
    assert rejected == "198.51.100.41", rejected
    spoofed_gateway = main._client_ip(await make_request("/api/auth/forgot", headers={
        "x-ny-client-ip": "203.0.113.42",
        "x-real-ip": "198.51.100.42",
    }))
    assert spoofed_gateway == "198.51.100.42", spoofed_gateway
    print("PASS gateway address requires the site gateway key")

    assert await main._open_database()
    main.DB_MIGRATED = True
    main._reset_rate.clear()
    main._script_mail = lambda to, subject, html: True

    same = {"x-real-ip": "203.0.113.70", "x-forwarded-for": "198.51.100.70"}
    accepted = 0
    for i in range(10):
        result = body_of(await main.auth_forgot(await make_request(
            "/api/auth/forgot", {"email": f"ip-reset-{i}@example.invalid"}, same)))
        accepted += int(bool(result.get("ok")))
    assert accepted == 10, accepted
    blocked = body_of(await main.auth_forgot(await make_request(
        "/api/auth/forgot", {"email": "ip-reset-same@example.invalid"}, same)))
    assert not blocked.get("ok"), blocked
    spoofed = body_of(await main.auth_forgot(await make_request(
        "/api/auth/forgot",
        {"email": "ip-reset-spoof@example.invalid"},
        {"x-real-ip": "203.0.113.70", "x-forwarded-for": "198.51.100.71"},
    )))
    assert not spoofed.get("ok"), spoofed
    other = body_of(await main.auth_forgot(await make_request(
        "/api/auth/forgot",
        {"email": "ip-reset-other@example.invalid"},
        {"x-real-ip": "203.0.113.71", "x-forwarded-for": "198.51.100.70"},
    )))
    assert other.get("ok"), other
    print("PASS reset limit follows X-Real-IP")

    await main.db_pool.close()
    print("CLIENT IP PASS")


if __name__ == "__main__":
    asyncio.run(run())
