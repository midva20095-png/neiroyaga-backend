"""Isolated admin PWA and support alerts; never changes the support delivery path."""
import asyncio
import base64
import hashlib
import io
import json
import logging
from functools import lru_cache
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageDraw

log = logging.getLogger("admin_alerts")
APP_URL = "/admin/app/"
SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_support_alerts (
    id BIGSERIAL PRIMARY KEY, client_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('text','photo','voice')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    seen_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS admin_support_alerts_unseen
    ON admin_support_alerts(id) WHERE seen_at IS NULL;
CREATE TABLE IF NOT EXISTS admin_push_devices (
    id TEXT PRIMARY KEY, endpoint TEXT NOT NULL, p256dh TEXT NOT NULL,
    auth TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS admin_push_identity (
    id INTEGER PRIMARY KEY CHECK (id=1), private_key TEXT NOT NULL,
    public_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_push_outbox_v1 (
    alert_id BIGINT NOT NULL REFERENCES admin_support_alerts(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL REFERENCES admin_push_devices(id) ON DELETE CASCADE,
    attempts INTEGER NOT NULL DEFAULT 0,
    due_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(alert_id,device_id)
);
CREATE INDEX IF NOT EXISTS admin_push_outbox_due ON admin_push_outbox_v1(due_at);
"""
MANIFEST = {
    "id": APP_URL, "name": "НейроЯга AI — админка сайта",
    "short_name": "НейроЯга Админ", "lang": "ru",
    "start_url": APP_URL, "scope": "/admin/", "display": "standalone",
    "background_color": "#0b0614", "theme_color": "#0b0614",
    "icons": [{"src": "/admin/icon/" + str(n) + ".png", "sizes": f"{n}x{n}",
               "type": "image/png", "purpose": "any maskable"} for n in (192, 512)]
}

# Strict allowlist: only browser push services, not arbitrary URLs supplied by clients.
def valid_endpoint(endpoint):
    try:
        u = urlsplit(endpoint)
        host = u.hostname or ""
        allowed = (host in {"fcm.googleapis.com", "android.googleapis.com",
                            "updates.push.services.mozilla.com", "web.push.apple.com",
                            "push.services.mozilla.com"}
                   or host.endswith(".push.apple.com")
                   or host.endswith(".notify.windows.com"))
        return (len(endpoint) <= 2048 and u.scheme == "https" and allowed
                and not u.username and not u.password and u.port in (None, 443)
                and bool(u.path.strip("/")) and not u.fragment)
    except (TypeError, ValueError):
        return False


def decode_key(value):
    if not isinstance(value, str) or len(value) > 160:
        raise ValueError("key")
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def validate_subscription(data):
    from cryptography.hazmat.primitives.asymmetric import ec
    if not isinstance(data, dict):
        raise ValueError("subscription")
    endpoint = data.get("endpoint", "")
    if not isinstance(endpoint, str) or not valid_endpoint(endpoint):
        raise ValueError("endpoint")
    keys = data.get("keys")
    if not isinstance(keys, dict):
        raise ValueError("keys")
    public, auth = keys.get("p256dh"), keys.get("auth")
    point, secret = decode_key(public), decode_key(auth)
    if len(point) != 65 or point[0] != 4 or len(secret) != 16:
        raise ValueError("keys")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    return hashlib.sha256(endpoint.encode()).hexdigest(), endpoint, public, auth


def make_identity():
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    key = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
    return (b64(key.private_bytes(serialization.Encoding.DER,
                                   serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption())),
            b64(key.public_key().public_bytes(serialization.Encoding.X962,
                                                serialization.PublicFormat.UncompressedPoint)))


@lru_cache(maxsize=3)
def icon_png(size):
    img = Image.new("RGB", (size, size), "#140c24")
    d = ImageDraw.Draw(img)
    s = size / 192
    point = lambda x, y: (round(x*s), round(y*s))
    d.rounded_rectangle((*point(28, 28), *point(164, 164)), radius=round(30*s), fill="#6532a0")
    d.line([point(57, 130), point(57, 62), point(110, 130), point(110, 62)], fill="#f3efff", width=round(12*s))
    d.ellipse((*point(126, 53), *point(146, 73)), fill="#00d4ff")
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


WORKER = r"""
self.addEventListener('push', event => {
  let payload = {};
  try { payload = event.data ? event.data.json() : {}; } catch (_) {}
  const title = 'НейроЯга AI — поддержка';
  const body = payload.test ? 'Проверка уведомлений' : 'Новое обращение. Откройте админку.';
  event.waitUntil(Promise.all([
    self.registration.showNotification(title, {
      body, icon: '/admin/icon/192.png',
      tag: payload.test ? 'ny-admin-test' : 'ny-admin-support',
      data: {url: '/admin/app/#support'}
    }),
    self.clients.matchAll({type:'window', includeUncontrolled:true}).then(list => {
      list.forEach(c => { if (new URL(c.url).pathname.startsWith('/admin/')) c.postMessage({type:'support-alert'}); });
    })
  ]));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(async list => {
    for (const c of list) {
      if (new URL(c.url).pathname.startsWith('/admin/')) {
        await c.navigate('/admin/app/#support'); return c.focus();
      }
    }
    return self.clients.openWindow('/admin/app/#support');
  }));
});
// No fetch handler: never cache HTML, API responses, tokens or client information.
"""


def send_push(device, private_key, test=False):
    from pywebpush import webpush, WebPushException
    import requests

    if not valid_endpoint(device["endpoint"]):
        return "expired"

    class NoRedirect(requests.Session):
        def request(self, method, url, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(method, url, **kwargs)

    try:
        with NoRedirect() as session:
            result = webpush(
                subscription_info={"endpoint": device["endpoint"],
                                   "keys": {"p256dh": device["p256dh"], "auth": device["auth"]}},
                data=json.dumps({"test": bool(test)}),
                vapid_private_key=private_key,
                vapid_claims={"sub": "https://babayagaland.ru"},
                ttl=300, timeout=8, requests_session=session,
            )
            return "sent" if 200 <= result.status_code < 300 else "failed"
    except WebPushException as exc:
        status = getattr(exc.response, "status_code", None)
        return "expired" if status in (404, 410) else "failed"
    except Exception:
        return "failed"


class AdminAlerts:
    def __init__(self, pool_getter):
        self.pool_getter = pool_getter
        self.ready_pool = None
        self.schema_lock = asyncio.Lock()
        self.task = None
        self.wakeup = asyncio.Event()

    async def pool(self):
        pool = self.pool_getter()
        if pool is None:
            raise RuntimeError("DB unavailable")
        if self.ready_pool is not pool:
            async with self.schema_lock:
                if self.ready_pool is not pool:
                    async with pool.acquire() as con:
                        await con.execute(SCHEMA)
                    self.ready_pool = pool
        return pool

    async def capture(self, client_id, body):
        # Save metadata and delivery jobs atomically before returning to the old bridge.
        kind = "photo" if body.startswith("data:image") else "voice" if body.startswith("data:audio") else "text"
        pool = await self.pool()
        async with pool.acquire() as con:
            async with con.transaction():
                alert_id = await con.fetchval("INSERT INTO admin_support_alerts(client_id,kind) VALUES($1,$2) RETURNING id", client_id, kind)
                await con.execute("INSERT INTO admin_push_outbox_v1(alert_id,device_id) SELECT $1,id FROM admin_push_devices", alert_id)
        self.kick()

    def kick(self):
        self.wakeup.set()
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.drain())

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def identity(self, con, create=False):
        row = await con.fetchrow("SELECT private_key, public_key FROM admin_push_identity WHERE id=1")
        if row is None and create:
            private, public = make_identity()
            await con.execute("INSERT INTO admin_push_identity(id,private_key,public_key) VALUES(1,$1,$2) ON CONFLICT DO NOTHING", private, public)
            row = await con.fetchrow("SELECT private_key, public_key FROM admin_push_identity WHERE id=1")
        return row

    async def drain(self):
        # No periodic database queries when the outbox is empty. Resume on startup
        # and on incoming events. Each device has a bounded retry schedule.
        try:
            while True:
                self.wakeup.clear()
                pool = await self.pool()
                async with pool.acquire() as con:
                    async with con.transaction():
                        await con.execute("DELETE FROM admin_push_outbox_v1 o USING admin_support_alerts a WHERE a.id=o.alert_id AND (a.created_at < now()-interval '5 minutes' OR o.attempts>=3)")
                        await con.execute("DELETE FROM admin_support_alerts WHERE created_at < now()-interval '90 days' AND seen_at IS NOT NULL")
                        key = await self.identity(con)
                        if not key:
                            return
                        jobs = await con.fetch("""SELECT o.alert_id,o.device_id,o.attempts,d.endpoint,d.p256dh,d.auth
                            FROM admin_push_outbox_v1 o JOIN admin_push_devices d ON d.id=o.device_id
                            WHERE o.due_at<=now() ORDER BY o.due_at LIMIT 10 FOR UPDATE OF o SKIP LOCKED""")
                        for job in jobs:
                            # Lease before sending; a crash can retry, not silently lose the job.
                            await con.execute("UPDATE admin_push_outbox_v1 SET attempts=attempts+1,due_at=now()+CASE WHEN attempts=0 THEN interval '30 seconds' ELSE interval '120 seconds' END WHERE alert_id=$1 AND device_id=$2", job["alert_id"], job["device_id"])
                    if not jobs:
                        delay = await con.fetchval("SELECT EXTRACT(EPOCH FROM MIN(due_at)-now())::float8 FROM admin_push_outbox_v1")
                if jobs:
                    results = await asyncio.gather(*[asyncio.to_thread(send_push, dict(job), key["private_key"]) for job in jobs])
                    async with pool.acquire() as con:
                        for job, result in zip(jobs, results):
                            if result == "expired":
                                await con.execute("DELETE FROM admin_push_devices WHERE id=$1", job["device_id"])
                            elif result == "sent" or job["attempts"]>=2:
                                await con.execute("DELETE FROM admin_push_outbox_v1 WHERE alert_id=$1 AND device_id=$2", job["alert_id"], job["device_id"])
                            if result == "failed":
                                log.warning("Admin push attempt failed")
                    continue
                if delay is None:
                    if self.wakeup.is_set():
                        continue
                    return
                try:
                    await asyncio.wait_for(self.wakeup.wait(), timeout=max(0.25, min(float(delay), 120.0)))
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Admin push outbox unavailable; pending jobs remain in PostgreSQL")


def install(app, check_admin, pool_getter, admin_page):
    alerts = AdminAlerts(pool_getter)

    @app.on_event("startup")
    async def resume_admin_push():
        # Only after the site's existing DB startup has run.
        if pool_getter() is not None:
            alerts.kick()

    @app.on_event("shutdown")
    async def stop_admin_push():
        await alerts.close()

    def denied():
        return JSONResponse({"ok": False, "error": "Войдите в админку"}, status_code=401)

    def unavailable():
        return JSONResponse({"ok": False, "error": "Уведомления временно недоступны"}, status_code=503)

    @app.get("/admin/app/")
    async def admin_app():
        return await admin_page()

    @app.get("/admin/manifest.webmanifest")
    async def manifest():
        return JSONResponse(MANIFEST, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})

    @app.get("/admin/sw.js")
    async def worker():
        return Response(WORKER, media_type="application/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/admin/"})

    @app.get("/admin/icon/{size}.png")
    async def icon(size: int):
        if size not in (180, 192, 512):
            return Response(status_code=404)
        return Response(icon_png(size), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/favicon.ico")
    async def favicon():
        return Response(icon_png(192), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/admin/alerts")
    async def list_alerts(request: Request, summary: int = 0):
        if not check_admin(request):
            return denied()
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                count = await con.fetchval("SELECT COUNT(*) FROM admin_support_alerts WHERE seen_at IS NULL")
                if summary == 1:
                    return {"ok": True, "unread": count}
                rows = await con.fetch("SELECT id, client_id, kind, created_at, seen_at FROM admin_support_alerts ORDER BY id DESC LIMIT 100")
            return {"ok": True, "unread": count, "items": [
                {"id": r["id"], "client_id": r["client_id"], "kind": r["kind"],
                 "at": r["created_at"].isoformat(), "seen": bool(r["seen_at"])} for r in rows]}
        except Exception:
            return unavailable()

    @app.post("/api/admin/alerts/read")
    async def read_alerts(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data = await request.json()
            through = int(data["through"])
            if through <= 0:
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            return JSONResponse({"ok": False, "error": "Неверный номер уведомления"}, status_code=400)
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                await con.execute("UPDATE admin_support_alerts SET seen_at=now() WHERE seen_at IS NULL AND id<=$1", through)
            return {"ok": True}
        except Exception:
            return unavailable()

    @app.get("/api/admin/push/status")
    async def push_status(request: Request):
        if not check_admin(request):
            return denied()
        try:
            pool = await alerts.pool()
            async with pool.acquire(timeout=3) as con:
                row = await con.fetchrow("""SELECT
                  (SELECT COUNT(*) FROM admin_push_devices) AS devices,
                  (SELECT COUNT(*) FROM admin_support_alerts WHERE seen_at IS NULL) AS unread,
                  (SELECT COUNT(*) FROM admin_push_outbox_v1) AS queued,
                  (SELECT COUNT(*) FROM admin_push_outbox_v1 WHERE attempts>0) AS attempted,
                  (SELECT EXISTS(SELECT 1 FROM admin_push_identity WHERE id=1)) AS key_ready,
                  (SELECT MIN(a.created_at) FROM admin_push_outbox_v1 o JOIN admin_support_alerts a ON a.id=o.alert_id) AS oldest
                """, timeout=3)
            return {"ok": True, "devices": row["devices"], "unread": row["unread"],
                    "queued": row["queued"], "attempted": row["attempted"], "key_ready": row["key_ready"],
                    "oldest": row["oldest"].isoformat() if row["oldest"] else None}
        except Exception:
            return unavailable()

    @app.get("/api/admin/push/key")
    async def key(request: Request):
        if not check_admin(request):
            return denied()
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                row = await alerts.identity(con, create=True)
            return {"ok": True, "public_key": row["public_key"]}
        except Exception:
            return unavailable()

    @app.post("/api/admin/push/subscribe")
    async def subscribe(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data = await request.json()
            device_id, endpoint, public, auth = validate_subscription(data)
        except (ValueError, TypeError, KeyError):
            return JSONResponse({"ok": False, "error": "Этот браузер или подписка не поддерживается"}, status_code=400)
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                async with con.transaction():
                    await con.execute("SELECT pg_advisory_xact_lock(601263119)")
                    existing = await con.fetchval("SELECT 1 FROM admin_push_devices WHERE id=$1", device_id)
                    if not existing and await con.fetchval("SELECT COUNT(*) FROM admin_push_devices") >= 10:
                        return JSONResponse({"ok": False, "error": "Лимит 10 устройств. Удалите старую подписку."}, status_code=409)
                    await con.execute("INSERT INTO admin_push_devices(id,endpoint,p256dh,auth) VALUES($1,$2,$3,$4) ON CONFLICT(id) DO UPDATE SET endpoint=EXCLUDED.endpoint,p256dh=EXCLUDED.p256dh,auth=EXCLUDED.auth", device_id, endpoint, public, auth)
            return {"ok": True, "device_id": device_id}
        except Exception:
            return unavailable()

    @app.post("/api/admin/push/unsubscribe")
    async def unsubscribe(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data = await request.json()
            endpoint = data.get("endpoint")
            if not isinstance(endpoint, str) or not valid_endpoint(endpoint):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            return JSONResponse({"ok": False, "error": "Неверная подписка"}, status_code=400)
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                await con.execute("DELETE FROM admin_push_devices WHERE id=$1", hashlib.sha256(endpoint.encode()).hexdigest())
            return {"ok": True}
        except Exception:
            return unavailable()

    @app.get("/api/admin/push/devices")
    async def devices(request: Request):
        if not check_admin(request):
            return denied()
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                rows = await con.fetch("SELECT id, created_at FROM admin_push_devices ORDER BY created_at DESC LIMIT 10")
            return {"ok": True, "items": [{"id": r["id"], "at": r["created_at"].isoformat()} for r in rows]}
        except Exception:
            return unavailable()

    @app.post("/api/admin/push/revoke")
    async def revoke(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data = await request.json()
            ident = data.get("id", "")
            if not isinstance(ident, str) or len(ident) != 64 or any(c not in "0123456789abcdef" for c in ident):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            return JSONResponse({"ok": False, "error": "Неверное устройство"}, status_code=400)
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                await con.execute("DELETE FROM admin_push_devices WHERE id=$1", ident)
            return {"ok": True}
        except Exception:
            return unavailable()

    @app.post("/api/admin/push/test")
    async def test_push(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data = await request.json()
            endpoint = data.get("endpoint", "")
            if not isinstance(endpoint, str) or not valid_endpoint(endpoint):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            return JSONResponse({"ok": False, "error": "Подключите уведомления на этом устройстве"}, status_code=400)
        try:
            pool = await alerts.pool()
            async with pool.acquire() as con:
                device = await con.fetchrow("SELECT id,endpoint,p256dh,auth FROM admin_push_devices WHERE id=$1", hashlib.sha256(endpoint.encode()).hexdigest())
                ident = await alerts.identity(con)
            if not device or not ident:
                return JSONResponse({"ok": False, "error": "Подписка не найдена"}, status_code=404)
            result = await asyncio.to_thread(send_push, dict(device), ident["private_key"], True)
            if result == "expired":
                async with pool.acquire() as con:
                    await con.execute("DELETE FROM admin_push_devices WHERE id=$1", device["id"])
            return {"ok": result == "sent", "error": "" if result == "sent" else "Push-сервис не принял уведомление. Подключите устройство заново."}
        except Exception:
            return unavailable()

    return alerts
