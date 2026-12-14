"""Owner-only news editor and public RSS; no external network or separate database."""
import asyncio
import datetime as dt
import html
import io
import hashlib
import json
import tempfile
import zipfile
import re
import uuid
import warnings
from email.utils import format_datetime
from xml.etree import ElementTree as ET
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from PIL import Image, ImageOps
from starlette.background import BackgroundTask

MAX_IMAGE=3*1024*1024
MAX_COVER=384*1024
MAX_ARTICLES=200
MAX_FEED=4*1024*1024
SCHEMA="""
CREATE TABLE IF NOT EXISTS site_news_v1(
 id UUID PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, category TEXT NOT NULL,
 cover BYTEA, published_at TIMESTAMPTZ, visible BOOLEAN NOT NULL DEFAULT FALSE,
 version INT NOT NULL DEFAULT 1, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
def reply(data,status=200):
    return JSONResponse(data,status_code=status,headers={"Cache-Control":"no-store"})
def clean(value,limit):
    if not isinstance(value,str) or not 1<=len(value.strip())<=limit or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]",value):
        raise ValueError("text")
    return value.strip()
def fields(data):
    if not isinstance(data,dict) or set(data)!={"id","title","body","category","visible","version"}:raise ValueError("fields")
    ident=uuid.UUID(data["id"])
    title,body,category=clean(data["title"],120),clean(data["body"],12000),clean(data["category"],60)
    visible,version=data["visible"],data["version"]
    if type(visible) is not bool or type(version) is not int or not 0<=version<2147483646:raise ValueError("version")
    return ident,title,body,category,visible,version
async def read_limited(request,limit):
    buf=bytearray()
    async for chunk in request.stream():
        if len(buf)+len(chunk)>limit:raise ValueError("size")
        buf.extend(chunk)
    return bytes(buf)
def image_cover(data):
    with warnings.catch_warnings():
        warnings.simplefilter("error",Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("JPEG","PNG","WEBP") or im.width*im.height>16_000_000:raise ValueError("image")
            im=ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1200,800))
            for q in (82,68,50):
                out=io.BytesIO()
                im.save(out,"WEBP",quality=q,method=4)
                if out.tell()<=MAX_COVER:return out.getvalue()
    raise ValueError("cover size")
def xml_feed(rows,origin):
    rss=ET.Element("rss",version="2.0")
    channel=ET.SubElement(rss,"channel")
    for tag,val in (("title","НЕЙРОЯГА AI — Новости"),("link",origin+"/novosti"),("description","Новости платформы НЕЙРОЯГА AI"),("language","ru")):
        ET.SubElement(channel,tag).text=val
    for r in rows:
        item=ET.SubElement(channel,"item")
        ident=str(r["id"])
        for tag,val in (("title",r["title"]),("link",origin+"/novosti?article="+ident),("category",r["category"]),("pubDate",format_datetime(r["published_at"].astimezone(dt.timezone.utc),usegmt=True))):
            ET.SubElement(item,tag).text=val
        ET.SubElement(item,"guid",isPermaLink="false").text="urn:uuid:"+ident
        ET.SubElement(item,"description").text="".join("<p>"+html.escape(line)+"</p>" for line in r["body"].splitlines() if line.strip())
        if r["cover_size"]:
            ET.SubElement(item,"enclosure",url=origin+"/site-news/cover/"+ident,length=str(r["cover_size"]),type="image/webp")
    out=ET.tostring(rss,encoding="utf-8",xml_declaration=True)
    if len(out)>MAX_FEED:raise ValueError("feed size")
    return out
SELECT_FIELDS="id,title,body,category,visible,published_at,version,COALESCE(octet_length(cover),0) AS cover_size"
def record(r):
    return dict(r,id=str(r["id"]),published_at=r["published_at"].isoformat() if r["published_at"] else None)
class News:
    def __init__(self,pool_getter):
        self.pool_getter=pool_getter
        self.ready=None
        self.lock=asyncio.Lock()
        self.export_lock=asyncio.Lock()
    async def pool(self):
        pool=self.pool_getter()
        if pool is None:raise RuntimeError("db")
        if self.ready is not pool:
            async with self.lock:
                if self.ready is not pool:
                    async with pool.acquire(timeout=3) as c:await c.execute(SCHEMA,timeout=5)
                    self.ready=pool
        return pool
def install(app,check_admin,pool_getter):
    svc=News(pool_getter)
    def owner(r):return check_admin(r) and getattr(r.state,"admin_role",None)=="owner"
    def denied(r):return reply({"ok":False,"error":"Недостаточно прав"},403 if check_admin(r) else 401)
    def unavailable():return reply({"ok":False,"error":"Новости временно недоступны"},503)
    @app.get("/api/admin/site-news")
    async def admin_list(request:Request):
        if not owner(request):return denied(request)
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                rows=await c.fetch("SELECT "+SELECT_FIELDS+" FROM site_news_v1 ORDER BY updated_at DESC LIMIT 200",timeout=5)
            return reply({"ok":True,"items":[record(r) for r in rows]})
        except Exception:return unavailable()
    @app.get("/api/admin/site-news/export")
    async def admin_export(request:Request):
        if not owner(request):return denied(request)
        if svc.export_lock.locked():return reply({"ok":False,"error":"Архив уже формируется"},409)
        # A consistent read-only snapshot, with bounded memory and no public draft media.
        stream=None
        try:
            async with svc.export_lock:
                stream=tempfile.SpooledTemporaryFile(max_size=2*1024*1024,mode="w+b")
                pool=await svc.pool()
                manifest={"format":"neiroyaga-site-news-v1","exported_at":dt.datetime.now(dt.timezone.utc).isoformat(),"items":[]}
                async with pool.acquire(timeout=3) as c:
                    async with c.transaction(isolation="repeatable_read",readonly=True):
                        with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=3) as archive:
                            async for row in c.cursor("SELECT "+SELECT_FIELDS+",cover,updated_at FROM site_news_v1 ORDER BY id",prefetch=5,timeout=10):
                                item=record(row)
                                image=item.pop("cover")
                                item["updated_at"]=item["updated_at"].isoformat()
                                if image:
                                    path="covers/"+item["id"]+".webp"
                                    archive.writestr(path,image,compress_type=zipfile.ZIP_STORED)
                                    item["cover_file"]=path
                                    item["cover_sha256"]=hashlib.sha256(image).hexdigest()
                                else:
                                    item["cover_file"]=None
                                    item["cover_sha256"]=None
                                manifest["items"].append(item)
                            manifest["count"]=len(manifest["items"])
                            archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2).encode("utf-8"))
                size=stream.tell()
                stream.seek(0)
            def chunks():
                try:
                    while True:
                        part=stream.read(65536)
                        if not part:break
                        yield part
                finally:stream.close()
            filename="neiroyaga-news-"+dt.datetime.now(dt.timezone.utc).date().isoformat()+".zip"
            return StreamingResponse(chunks(),media_type="application/zip",headers={"Cache-Control":"no-store","Content-Disposition":'attachment; filename="'+filename+'"',"Content-Length":str(size),"X-Content-Type-Options":"nosniff"},background=BackgroundTask(stream.close))
        except BaseException as error:
            if stream is not None:stream.close()
            if not isinstance(error,Exception):raise
            return unavailable()
    @app.post("/api/admin/site-news")
    async def admin_save(request:Request):
        if not owner(request):return denied(request)
        try:
            import json
            ident,title,body,category,visible,version=fields(json.loads(await read_limited(request,65536)))
        except (ValueError,TypeError,KeyError,AttributeError):return reply({"ok":False,"error":"Проверьте заголовок, текст и категорию"},400)
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                async with c.transaction():
                    await c.execute("SELECT pg_advisory_xact_lock(617394202)")
                    if version==0:
                        if await c.fetchval("SELECT count(*) FROM site_news_v1")>=MAX_ARTICLES:return reply({"ok":False,"error":"Достигнут лимит редакции 200 публикаций"},409)
                        saved=await c.fetchrow("INSERT INTO site_news_v1(id,title,body,category,visible,published_at) VALUES($1,$2,$3,$4,$5,CASE WHEN $5 THEN now() END) ON CONFLICT DO NOTHING RETURNING "+SELECT_FIELDS,ident,title,body,category,visible)
                    else:
                        saved=await c.fetchrow("UPDATE site_news_v1 SET title=$2,body=$3,category=$4,visible=$5,published_at=CASE WHEN $5 THEN COALESCE(published_at,now()) ELSE published_at END,version=version+1,updated_at=now() WHERE id=$1 AND version=$6 RETURNING "+SELECT_FIELDS,ident,title,body,category,visible,version)
                    if not saved:return reply({"ok":False,"error":"Публикация изменилась. Обновите список."},409)
                    if visible:
                        rows=await c.fetch("SELECT "+SELECT_FIELDS+" FROM site_news_v1 WHERE visible ORDER BY published_at DESC,id")
                        xml_feed(rows,"https://neiroyaga-website-production.up.railway.app")
            return reply({"ok":True,"item":record(saved)})
        except ValueError:return reply({"ok":False,"error":"Лента превышает допустимый размер"},409)
        except Exception:return unavailable()
    @app.post("/api/admin/site-news/cover")
    async def admin_cover(request:Request,id:uuid.UUID,version:int):
        if not owner(request):return denied(request)
        try:data=await asyncio.to_thread(image_cover,await read_limited(request,MAX_IMAGE))
        except Exception:return reply({"ok":False,"error":"Изображение JPEG, PNG или WebP до 3 МБ; не более 16 Мп"},400)
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                async with c.transaction():
                    await c.execute("SELECT pg_advisory_xact_lock(617394202)")
                    row=await c.fetchrow("UPDATE site_news_v1 SET cover=$3,version=version+1,updated_at=now() WHERE id=$1 AND version=$2 RETURNING "+SELECT_FIELDS,id,version,data,timeout=5)
                    if row and row["visible"]:
                        rows=await c.fetch("SELECT "+SELECT_FIELDS+" FROM site_news_v1 WHERE visible ORDER BY published_at DESC,id")
                        xml_feed(rows,"https://neiroyaga-website-production.up.railway.app")
            return reply({"ok":True,"item":record(row)}) if row else reply({"ok":False,"error":"Обновите публикацию"},409)
        except ValueError:return reply({"ok":False,"error":"Лента превышает допустимый размер"},409)
        except Exception:return unavailable()
    @app.get("/api/admin/site-news/cover")
    async def admin_preview(request:Request,id:uuid.UUID):
        if not owner(request):return denied(request)
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                data=await c.fetchval("SELECT cover FROM site_news_v1 WHERE id=$1",id,timeout=3)
            if not data:return reply({"ok":False},404)
            return Response(data,media_type="image/webp",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
        except Exception:return unavailable()
    @app.post("/api/admin/site-news/remove-cover")
    async def remove_cover(request:Request,id:uuid.UUID,version:int):
        if not owner(request):return denied(request)
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                row=await c.fetchrow("UPDATE site_news_v1 SET cover=NULL,version=version+1,updated_at=now() WHERE id=$1 AND version=$2 RETURNING "+SELECT_FIELDS,id,version,timeout=5)
            return reply({"ok":True,"item":record(row)}) if row else reply({"ok":False,"error":"Обновите публикацию"},409)
        except Exception:return unavailable()
    @app.get("/api/site-news/rss")
    async def rss(origin:str="https://babayagaland.ru"):
        if origin not in ("https://babayagaland.ru","https://www.babayagaland.ru","https://neiroyaga-website-production.up.railway.app"):return reply({"ok":False},400)
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                rows=await c.fetch("SELECT "+SELECT_FIELDS+" FROM site_news_v1 WHERE visible ORDER BY published_at DESC,id",timeout=5)
            return Response(xml_feed(rows,origin),media_type="application/rss+xml",headers={"Cache-Control":"public, max-age=60","X-Content-Type-Options":"nosniff"})
        except Exception:return unavailable()
    @app.get("/api/site-news/cover/{id}")
    async def cover(id:uuid.UUID):
        try:
            pool=await svc.pool()
            async with pool.acquire(timeout=3) as c:
                data=await c.fetchval("SELECT cover FROM site_news_v1 WHERE id=$1 AND visible",id,timeout=3)
            if not data:return reply({"ok":False},404)
            return Response(data,media_type="image/webp",headers={"Cache-Control":"public, max-age=60","X-Content-Type-Options":"nosniff"})
        except Exception:return unavailable()
    return svc
