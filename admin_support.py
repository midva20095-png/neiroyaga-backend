"""Read-only support archive and independent admin workflow.

Never modifies customer cases, messages, delivery, attachment storage or Telegram.
"""
import asyncio
import uuid
from fastapi import Request
from fastapi.responses import JSONResponse

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_case_workflow_v1 (
    case_id UUID PRIMARY KEY,
    stage TEXT NOT NULL CHECK(stage IN ('new','working','waiting','resolved')),
    note TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
STAGES = {"new","working","waiting","resolved"}


def validate_workflow(data):
    ident = uuid.UUID(str(data.get("case_id","")))
    stage = data.get("stage")
    note = data.get("note","")
    version = data.get("version")
    if not isinstance(stage,str) or stage not in STAGES or not isinstance(note,str) or len(note)>4000:
        raise ValueError("workflow")
    if type(version) is not int or not 0<=version<2147483647:
        raise ValueError("version")
    return ident,stage,note.strip(),version


class AdminSupport:
    def __init__(self,pool_getter):
        self.pool_getter=pool_getter
        self.ready_pool=None
        self.lock=asyncio.Lock()

    async def pool(self):
        pool=self.pool_getter()
        if pool is None:
            raise RuntimeError("db")
        if self.ready_pool is not pool:
            async with self.lock:
                if self.ready_pool is not pool:
                    async with pool.acquire(timeout=3) as con:
                        await con.execute(SCHEMA,timeout=5)
                    self.ready_pool=pool
        return pool

    async def archive_ready(self,con):
        return bool(await con.fetchval("SELECT to_regclass('public.support_case_v2') IS NOT NULL AND to_regclass('public.support_case_message_v2') IS NOT NULL"))


def install(app,check_admin,pool_getter):
    service=AdminSupport(pool_getter)

    def err(msg,status):
        return JSONResponse({"ok":False,"error":msg},status_code=status)

    def missing():
        return err("Архив v2 недоступен в этой базе. Старый чат продолжает работать отдельно.",503)

    def workflow(row):
        return {"stage":row["stage"],"note":row["note"],"version":row["version"],"updated_at":row["updated_at"].isoformat()} if row else {"stage":"new","note":"","version":0,"updated_at":None}

    @app.get("/api/admin/support/live-history")
    async def live_history(request:Request,client_id:str,before:int=0):
        if not check_admin(request):
            return err("Войдите в админку",401)
        if not client_id or len(client_id)>256 or before<0 or before>9223372036854775807:
            return err("Неверный идентификатор или курсор",400)
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await con.fetchval("SELECT to_regclass('public.support_msgs') IS NOT NULL"):
                    return err("История старого чата недоступна",503)
                rows=await con.fetch("""SELECT id,role,
                    CASE WHEN payload LIKE 'data:%' THEN NULL ELSE left(payload,4000) END AS body,
                    payload LIKE 'data:%' AS attachment,created_at
                    FROM support_msgs WHERE client_id=$1 AND ($2::bigint=0 OR id<$2)
                    ORDER BY id DESC LIMIT 51""",client_id,before,timeout=5)
            return {"ok":True,"client_id":client_id,"more":len(rows)>50,
                    "items":[{"id":r["id"],"role":r["role"],"text":r["body"],
                    "attachment":r["attachment"],"at":r["created_at"].isoformat()} for r in rows[:50]]}
        except Exception:
            return err("Не удалось прочитать историю",503)

    @app.get("/api/admin/support/cases")
    async def cases(request:Request,q:str="",stage:str="",page:int=1):
        if not check_admin(request):
            return err("Войдите в админку",401)
        if stage and stage not in STAGES:
            return err("Неверный фильтр",400)
        q=q.strip().lower()[:120]
        where="""($1='' OR position($1 in lower(c.id::text))>0 OR position($1 in lower(c.owner_key))>0)
                 AND ($2='' OR COALESCE(w.stage,'new')=$2)"""
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await service.archive_ready(con):
                    return missing()
                count=await con.fetchval("SELECT COUNT(*) FROM support_case_v2 c LEFT JOIN admin_case_workflow_v1 w ON w.case_id=c.id WHERE "+where,q,stage,timeout=5)
                page=min(max(1,page),max(1,(count+29)//30))
                rows=await con.fetch("""SELECT c.id,c.owner_kind,c.owner_key,c.status,c.created_at,c.closed_at,
                    COALESCE(w.stage,'new') AS stage,last_msg.created_at AS last_at,last_msg.role AS last_role
                    FROM support_case_v2 c LEFT JOIN admin_case_workflow_v1 w ON w.case_id=c.id
                    LEFT JOIN LATERAL (SELECT created_at,role FROM support_case_message_v2 m WHERE m.case_id=c.id ORDER BY id DESC LIMIT 1) last_msg ON TRUE
                    WHERE """+where+""" ORDER BY COALESCE(last_msg.created_at,c.created_at) DESC,c.id LIMIT 30 OFFSET $3""",q,stage,(page-1)*30,timeout=5)
            return {"ok":True,"total":int(count),"page":page,"limit":30,"items":[{"id":str(r["id"]),"owner_kind":r["owner_kind"],
                "owner_key":r["owner_key"],"chat_status":r["status"],"stage":r["stage"],"at":(r["last_at"] or r["created_at"]).isoformat(),"last_role":r["last_role"]} for r in rows]}
        except Exception:
            return err("Не удалось загрузить архив",503)

    @app.get("/api/admin/support/case/{case_id}")
    async def case(request:Request,case_id:uuid.UUID,before:int=0):
        if not check_admin(request):
            return err("Войдите в админку",401)
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await service.archive_ready(con):
                    return missing()
                c=await con.fetchrow("SELECT id,owner_kind,owner_key,status,created_at,closed_at FROM support_case_v2 WHERE id=$1",case_id)
                if not c:
                    return err("Обращение не найдено",404)
                w=await con.fetchrow("SELECT stage,note,version,updated_at FROM admin_case_workflow_v1 WHERE case_id=$1",case_id)
                rows=await con.fetch("""SELECT id,role,CASE WHEN attachment_key IS NOT NULL OR body LIKE 'data:%' THEN NULL ELSE left(body,4000) END AS body,
                      (attachment_key IS NOT NULL OR COALESCE(body LIKE 'data:%',false)) AS attachment,created_at
                      FROM support_case_message_v2 WHERE case_id=$1 AND ($2::bigint<=0 OR id<$2)
                      ORDER BY id DESC LIMIT 51""",case_id,before,timeout=5)
            return {"ok":True,"id":str(c["id"]),"owner_kind":c["owner_kind"],"owner_key":c["owner_key"],"chat_status":c["status"],
                    "workflow":workflow(w),"more":len(rows)>50,"items":[{"id":r["id"],"role":r["role"],"text":r["body"],
                    "attachment":r["attachment"],"at":r["created_at"].isoformat()} for r in rows[:50]]}
        except Exception:
            return err("Не удалось загрузить обращение",503)

    @app.post("/api/admin/support/workflow")
    async def save(request:Request):
        if not check_admin(request):
            return err("Войдите в админку",401)
        try:
            ident,stage,note,version=validate_workflow(await request.json())
        except (ValueError,TypeError,AttributeError):
            return err("Проверьте статус и заметку",400)
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await service.archive_ready(con):
                    return missing()
                if not await con.fetchval("SELECT 1 FROM support_case_v2 WHERE id=$1",ident):
                    return err("Обращение не найдено",404)
                if version==0:
                    row=await con.fetchrow("""INSERT INTO admin_case_workflow_v1(case_id,stage,note) VALUES($1,$2,$3)
                        ON CONFLICT DO NOTHING RETURNING stage,note,version,updated_at""",ident,stage,note)
                else:
                    row=await con.fetchrow("""UPDATE admin_case_workflow_v1 SET stage=$2,note=$3,version=version+1,updated_at=now()
                        WHERE case_id=$1 AND version=$4 RETURNING stage,note,version,updated_at""",ident,stage,note,version)
            if not row:
                return err("Запись изменена в другой сессии. Обновите обращение.",409)
            return {"ok":True,"workflow":workflow(row)}
        except Exception:
            return err("Не удалось сохранить статус",503)
    return service
