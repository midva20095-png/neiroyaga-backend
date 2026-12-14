"""Site contact forms. Separate owner-only inbox in existing PostgreSQL."""
import asyncio
import datetime as dt
import hmac
import json
import os
import re
import time
import uuid
from urllib.parse import urlsplit
from fastapi import Request
from fastapi.responses import JSONResponse

POLICY="contact-v1"
LIMIT=5000
SCHEMA="""
CREATE TABLE IF NOT EXISTS site_contact_v1(
 id UUID PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('about','copyright')),
 name TEXT NOT NULL,email TEXT NOT NULL,phone TEXT NOT NULL,url TEXT NOT NULL,
 message TEXT NOT NULL,consent_version TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','in_progress','closed')),
 version INT NOT NULL DEFAULT 1,updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS site_contact_v1_status_date ON site_contact_v1(status,created_at DESC);
"""
def reply(data,status=200):
    return JSONResponse(data,status_code=status,headers={"Cache-Control":"no-store"})
def string(value,limit,required=True):
    if not isinstance(value,str) or len(value)>limit or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]",value):raise ValueError("text")
    value=value.strip()
    if required and not value:raise ValueError("required")
    return value
def fields(data):
    if not isinstance(data,dict) or set(data)!={"id","kind","name","email","phone","url","message","consent"}:raise ValueError("fields")
    ident=uuid.UUID(data["id"])
    kind=data["kind"]
    if kind not in ("about","copyright") or data["consent"] is not True:raise ValueError("consent")
    name=string(data["name"],120)
    email=string(data["email"],254)
    if not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+",email) or any(ord(c)<32 for c in email):raise ValueError("email")
    phone=string(data["phone"],50,False)
    url=string(data["url"],2048,False)
    if kind=="about":
        if phone or url:raise ValueError("fields")
    else:
        parsed=urlsplit(url)
        if parsed.scheme not in ("http","https") or not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in url):raise ValueError("url")
    message=string(data["message"],1000 if kind=="about" else 6000)
    return ident,kind,name,email,phone,url,message,POLICY
async def body(request):
    if request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":raise ValueError("content")
    buf=bytearray()
    async for part in request.stream():
        if len(buf)+len(part)>32768:raise ValueError("size")
        buf.extend(part)
    return json.loads(buf)
def record(r):
    return dict(r,id=str(r["id"]),created_at=r["created_at"].isoformat(),updated_at=r["updated_at"].isoformat())
class Inbox:
    def __init__(self,pool_getter,key_getter):
        self.pool_getter=pool_getter
        self.key_getter=key_getter
        self.ready=None
        self.lock=asyncio.Lock()
        self.tokens=30.
        self.last=time.monotonic()
    def trusted(self,r):
        key=self.key_getter()
        return len(key)>=32 and hmac.compare_digest(key.encode(),r.headers.get("x-site-forms-key","").encode())
    def allow(self):
        now=time.monotonic()
        self.tokens=min(30.,self.tokens+(now-self.last)/2)
        self.last=now
        if self.tokens<1:return False
        self.tokens-=1
        return True
    async def pool(self):
        p=self.pool_getter()
        if p is None:raise RuntimeError("db")
        if self.ready is not p:
            async with self.lock:
                if self.ready is not p:
                    async with p.acquire(timeout=3) as c:await c.execute(SCHEMA,timeout=5)
                    self.ready=p
        return p
def install(app,check_admin,pool_getter,key_getter=None):
    svc=Inbox(pool_getter,key_getter or (lambda:os.getenv("SITE_GROWTH_KEY","")))
    def owner(r):return check_admin(r) and getattr(r.state,"admin_role",None)=="owner"
    def denied(r):return reply({"ok":False,"error":"Недостаточно прав"},403 if check_admin(r) else 401)
    def unavailable():return reply({"ok":False,"error":"Не удалось принять обращение. Повторите позже или используйте почту."},503)
    @app.post("/api/site-contact")
    async def submit(request:Request):
        if not svc.trusted(request):return reply({"ok":False},403)
        if not svc.allow():return reply({"ok":False,"error":"Слишком много запросов. Повторите позже."},429)
        try:values=fields(await body(request))
        except (ValueError,TypeError,AttributeError,KeyError):return reply({"ok":False,"error":"Проверьте поля и согласие"},400)
        try:
            p=await svc.pool()
            async with p.acquire(timeout=3) as c:
                async with c.transaction():
                    await c.execute("SELECT pg_advisory_xact_lock(617394203)")
                    row=await c.fetchrow("SELECT kind,name,email,phone,url,message,consent_version FROM site_contact_v1 WHERE id=$1",values[0])
                    if row:
                        if tuple(row)!=values[1:]:return reply({"ok":False,"error":"Номер уже использован для другого обращения"},409)
                    else:
                        if await c.fetchval("SELECT count(*) FROM site_contact_v1")>=LIMIT:return unavailable()
                        await c.execute("INSERT INTO site_contact_v1(id,kind,name,email,phone,url,message,consent_version) VALUES($1,$2,$3,$4,$5,$6,$7,$8)",*values)
            return reply({"ok":True,"id":str(values[0])})
        except Exception:return unavailable()
    @app.get("/api/admin/site-contact")
    async def inbox(request:Request,status:str="all",page:int=1):
        if not owner(request):return denied(request)
        if status not in ("all","new","in_progress","closed") or not 1<=page<=100:return reply({"ok":False,"error":"Фильтр"},400)
        try:
            p=await svc.pool()
            async with p.acquire(timeout=3) as c:
                rows=await c.fetch("SELECT * FROM site_contact_v1 WHERE $1='all' OR status=$1 ORDER BY created_at DESC,id LIMIT 50 OFFSET $2",status,(page-1)*50,timeout=5)
                count=await c.fetchval("SELECT count(*) FROM site_contact_v1 WHERE $1='all' OR status=$1",status,timeout=5)
            return reply({"ok":True,"items":[record(r) for r in rows],"total":count,"page":page,"limit":50,"configured":len(svc.key_getter())>=32})
        except Exception:return unavailable()
    @app.post("/api/admin/site-contact/status")
    async def update_status(request:Request):
        if not owner(request):return denied(request)
        try:
            d=await body(request)
            if not isinstance(d,dict) or set(d)!={"id","status","version"} or d["status"] not in ("new","in_progress","closed") or type(d["version"]) is not int or not 1<=d["version"]<2147483646:raise ValueError("fields")
            ident=uuid.UUID(d["id"])
        except (ValueError,TypeError,AttributeError,KeyError):return reply({"ok":False,"error":"Проверьте статус"},400)
        try:
            p=await svc.pool()
            async with p.acquire(timeout=3) as c:
                row=await c.fetchrow("UPDATE site_contact_v1 SET status=$2,version=version+1,updated_at=now() WHERE id=$1 AND version=$3 RETURNING *",ident,d["status"],d["version"],timeout=5)
            return reply({"ok":True,"item":record(row)}) if row else reply({"ok":False,"error":"Обращение изменилось. Обновите список."},409)
        except Exception:return unavailable()
    @app.post("/api/admin/site-contact/delete")
    async def delete_closed(request:Request):
        if not owner(request):return denied(request)
        try:
            d=await body(request)
            if not isinstance(d,dict) or set(d)!={"id","version","confirm"} or d["confirm"] is not True or type(d["version"]) is not int or not 1<=d["version"]<2147483646:raise ValueError("fields")
            ident=uuid.UUID(d["id"])
        except (ValueError,TypeError,AttributeError,KeyError):return reply({"ok":False,"error":"Подтвердите удаление закрытого обращения"},400)
        try:
            p=await svc.pool()
            async with p.acquire(timeout=3) as c:
                removed=await c.fetchval("DELETE FROM site_contact_v1 WHERE id=$1 AND version=$2 AND status='closed' RETURNING id",ident,d["version"],timeout=5)
            return reply({"ok":True}) if removed else reply({"ok":False,"error":"Удалить можно только закрытое обращение актуальной версии"},409)
        except Exception:return unavailable()
    return svc
