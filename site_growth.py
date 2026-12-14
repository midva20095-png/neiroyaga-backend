"""First-party, consent-gated aggregate analytics and internal promotions.
No visitor ID, account, IP, URL query, fingerprint or event-level history stored.
Public ingestion is restricted to the configured website proxy.
"""
import asyncio
import datetime as dt
import hmac
import json
import os
import re
import time
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

VERSION = "v3"
TTL = 15552000
RETENTION = 90
PAGES = frozenset(("/", "/aiayaga", "/kabinet", "/lenta", "/glavnoegeneratoraga2", "/o-nas", "/novosti", "/centr-podderzhki", "/druzheljubnaja-podderzhka-babayagaland", "/dokument_augaai", "/zaschita-personalnykh-dannykh", "/avtorskie-prava-babayagaland", "/pravila-oplaty-i-nevozvrat", "/privacy", "/glavnaymenuigr", "/neuroyaga-labyrinth-game", "/igragalaktikaruw1", "/pacman-game", "/kvadrostekai", "/oxotnikai", "/augaznaharkaai", "/quest-the-mystery-of-neuroyaga", "/retro-caveman", "/retro-super-cat", "/retro-tank-battle", "/retro-road-racing", "/404"))
TARGETS = PAGES - {"/404", "/privacy", "/zaschita-personalnykh-dannykh", "/avtorskie-prava-babayagaland", "/pravila-oplaty-i-nevozvrat"} | {"/kabinet?pay=1", "/aiayaga?open=chat", "/aiayaga?open=image", "/aiayaga?open=video", "/aiayaga?open=audio", "/aiayaga?open=templates"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS site_growth_campaign_v1 (
 id UUID PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
 target TEXT NOT NULL, enabled BOOLEAN NOT NULL DEFAULT FALSE,
 version INT NOT NULL DEFAULT 1, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS site_growth_daily_v1 (
 day DATE NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('page_view','ad_impression','ad_click')),
 dimension TEXT NOT NULL, count BIGINT NOT NULL DEFAULT 0 CHECK(count>=0),
 PRIMARY KEY(day,kind,dimension)
);
"""
def choice(raw, now=None):
    now = int(time.time()) if now is None else now
    m = re.fullmatch(r"v3\.([01])([01])\.(\d{10})", raw or "")
    if not m or not now < int(m[3]) <= now + TTL:
        return False, False
    return m[1] == "1", m[2] == "1"

def campaign_fields(data):
    if not isinstance(data,dict) or set(data) != {"id","title","description","target","enabled","version"}:
        raise ValueError("fields")
    ident=uuid.UUID(data["id"])
    title,desc,target,enabled,version=(data[k] for k in ("title","description","target","enabled","version"))
    if not isinstance(title,str) or not 1<=len(title.strip())<=80 or not isinstance(desc,str) or not 1<=len(desc.strip())<=240 or target not in TARGETS or type(enabled) is not bool or type(version) is not int or not 0<=version<2147483646:
        raise ValueError("fields")
    return ident,title.strip(),desc.strip(),target,enabled,version

def event_fields(data):
    if not isinstance(data,dict) or set(data)!={"kind","dimension"}:
        raise ValueError("fields")
    kind,dimension=data["kind"],data["dimension"]
    if kind=="page_view" and isinstance(dimension,str) and dimension in PAGES:
        return kind,dimension
    if kind in ("ad_impression","ad_click") and isinstance(dimension,str):
        return kind,str(uuid.UUID(dimension))
    raise ValueError("event")

async def small_json(request):
    if request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
        raise ValueError("content")
    buf=bytearray()
    async for part in request.stream():
        if len(buf)+len(part)>2048:
            raise ValueError("size")
        buf.extend(part)
    return json.loads(buf)

def reply(data,status=200):
    return JSONResponse(data,status_code=status,headers={"Cache-Control":"no-store"})

class Growth:
    def __init__(self,pool_getter,key_getter=None):
        self.pool_getter=pool_getter
        self.key_getter=key_getter or (lambda:os.getenv("SITE_GROWTH_KEY",""))
        self.ready=None
        self.lock=asyncio.Lock()
        self.cleanup_day=None
        self.bucket=600.0
        self.last=time.monotonic()
    def configured(self):
        return len(self.key_getter())>=32
    def trusted(self,r):
        key=self.key_getter()
        return len(key)>=32 and hmac.compare_digest(key.encode(),r.headers.get("x-site-growth-key","").encode())
    def allow(self):
        now=time.monotonic()
        self.bucket=min(600.0,self.bucket+(now-self.last)*10)
        self.last=now
        if self.bucket<1:return False
        self.bucket-=1
        return True
    async def pool(self):
        p=self.pool_getter()
        if p is None:raise RuntimeError("db")
        if self.ready is not p:
            async with self.lock:
                if self.ready is not p:
                    async with p.acquire(timeout=3) as c:await c.execute(SCHEMA,timeout=5)
                    self.ready=p
                    self.cleanup_day=None
        today=dt.datetime.now(dt.timezone.utc).date()
        if self.cleanup_day!=today:
            async with self.lock:
                if self.cleanup_day!=today:
                    async with p.acquire(timeout=3) as c:await c.execute("DELETE FROM site_growth_daily_v1 WHERE day < $1",today-dt.timedelta(days=RETENTION-1),timeout=5)
                    self.cleanup_day=today
        return p

def install(app,check_admin,pool_getter,key_getter=None):
    svc=Growth(pool_getter,key_getter)
    def owner(r):
        return check_admin(r) and getattr(r.state,"admin_role",None)=="owner"
    def denied(r):
        return reply({"ok":False,"error":"Недостаточно прав"},403 if check_admin(r) else 401)
    def unavailable():
        return reply({"ok":False,"error":"Раздел временно недоступен"},503)
    def gate(r,category):
        if not svc.trusted(r):return reply({"ok":False},403)
        if not choice(r.headers.get("x-site-choice",""))[category]:return reply({"ok":False},403)
        if not svc.allow():return reply({"ok":False},429)
        return None

    @app.get("/api/site-growth/campaign")
    async def public_campaign(request:Request):
        blocked=gate(request,1)
        if blocked:return blocked
        try:
            p=await svc.pool()
            async with p.acquire(timeout=2) as c:
                row=await c.fetchrow("SELECT id,title,description,target FROM site_growth_campaign_v1 WHERE enabled ORDER BY updated_at DESC,id LIMIT 1",timeout=3)
            return reply({"ok":True,"campaign":dict(row,id=str(row["id"])) if row else None})
        except Exception:return unavailable()

    @app.post("/api/site-growth/event")
    async def public_event(request:Request):
        if not svc.trusted(request):return reply({"ok":False},403)
        try:kind,dimension=event_fields(await small_json(request))
        except (ValueError,TypeError,KeyError,AttributeError):return reply({"ok":False},400)
        blocked=gate(request,0 if kind=="page_view" else 1)
        if blocked:return blocked
        try:
            p=await svc.pool()
            async with p.acquire(timeout=2) as c:
                if kind!="page_view" and not await c.fetchval("SELECT 1 FROM site_growth_campaign_v1 WHERE id=$1 AND enabled",uuid.UUID(dimension),timeout=3):
                    return reply({"ok":False},404)
                await c.execute("""INSERT INTO site_growth_daily_v1(day,kind,dimension,count) VALUES($1,$2,$3,1)
                ON CONFLICT(day,kind,dimension) DO UPDATE SET count=site_growth_daily_v1.count+1""",dt.datetime.now(dt.timezone.utc).date(),kind,dimension,timeout=3)
            return reply({"ok":True})
        except Exception:return unavailable()

    @app.get("/api/admin/site-growth")
    async def report(request:Request,days:int=30):
        if not owner(request):return denied(request)
        if days not in (7,30,90):return reply({"ok":False,"error":"Период 7, 30 или 90 дней"},400)
        try:
            p=await svc.pool()
            start=dt.datetime.now(dt.timezone.utc).date()-dt.timedelta(days=days-1)
            async with p.acquire(timeout=3) as c:
                rows=await c.fetch("SELECT kind,dimension,SUM(count)::bigint AS count FROM site_growth_daily_v1 WHERE day >= $1 GROUP BY kind,dimension ORDER BY kind,count DESC",start,timeout=5)
                daily=await c.fetch("SELECT day,kind,SUM(count)::bigint AS count FROM site_growth_daily_v1 WHERE day >= $1 GROUP BY day,kind ORDER BY day,kind",start,timeout=5)
                campaigns=await c.fetch("SELECT id,title,description,target,enabled,version FROM site_growth_campaign_v1 ORDER BY updated_at DESC,id LIMIT 50",timeout=3)
            return reply({"ok":True,"configured":svc.configured(),"days":days,"retention":RETENTION,"timezone":"UTC","items":[dict(r) for r in rows],"daily":[dict(r,day=r["day"].isoformat()) for r in daily],"campaigns":[dict(r,id=str(r["id"])) for r in campaigns],"targets":sorted(TARGETS)})
        except Exception:return unavailable()

    @app.post("/api/admin/site-growth/campaign")
    async def save_campaign(request:Request):
        if not owner(request):return denied(request)
        try:ident,title,desc,target,enabled,version=campaign_fields(await small_json(request))
        except (ValueError,TypeError,AttributeError,KeyError):return reply({"ok":False,"error":"Проверьте название, описание и ссылку"},400)
        try:
            p=await svc.pool()
            async with p.acquire(timeout=3) as c:
                async with c.transaction():
                    if version==0:
                        await c.execute("SELECT pg_advisory_xact_lock(617394201)")
                        if await c.fetchval("SELECT count(*) FROM site_growth_campaign_v1")>=50:return reply({"ok":False,"error":"Лимит 50 кампаний"},409)
                        saved=await c.fetchval("INSERT INTO site_growth_campaign_v1(id,title,description,target,enabled) VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING version",ident,title,desc,target,enabled)
                    else:
                        saved=await c.fetchval("UPDATE site_growth_campaign_v1 SET title=$2,description=$3,target=$4,enabled=$5,version=version+1,updated_at=now() WHERE id=$1 AND version=$6 RETURNING version",ident,title,desc,target,enabled,version)
            return reply({"ok":True,"version":saved}) if saved else reply({"ok":False,"error":"Кампания изменена. Обновите список."},409)
        except Exception:return unavailable()
    return svc
