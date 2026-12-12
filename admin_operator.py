"""Operator inbox on the existing live support channel. No second Telegram delivery."""
import asyncio
import base64
import binascii
import re
import time
import uuid
import secrets
import hashlib
from fastapi import Request
from fastapi.responses import JSONResponse

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_dialog_v1 (
 client_id TEXT PRIMARY KEY, verified_email TEXT, reported_place TEXT NOT NULL DEFAULT '',
 note TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL DEFAULT 'open' CHECK(stage IN ('open','resolved')),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admin_dialog_msg_v1 (
 id BIGSERIAL PRIMARY KEY, client_id TEXT NOT NULL REFERENCES admin_dialog_v1(client_id),
 request_id UUID UNIQUE, role TEXT NOT NULL CHECK(role IN ('user','operator')),
 actor TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, state TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS admin_dialog_msg_cursor_v1 ON admin_dialog_msg_v1(client_id,id DESC);
CREATE INDEX IF NOT EXISTS admin_dialog_order_v1 ON admin_dialog_v1(updated_at DESC);
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal';
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS assigned_to TEXT NOT NULL DEFAULT '';
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS read_through BIGINT NOT NULL DEFAULT 0;
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS geo_country TEXT NOT NULL DEFAULT '';
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS geo_city TEXT NOT NULL DEFAULT '';
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS geo_country_code TEXT NOT NULL DEFAULT '';
ALTER TABLE admin_dialog_v1 ADD COLUMN IF NOT EXISTS geo_at TIMESTAMPTZ;
ALTER TABLE admin_dialog_msg_v1 ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS admin_dialog_rating_v1 (
 id BIGSERIAL PRIMARY KEY, client_id TEXT NOT NULL REFERENCES admin_dialog_v1(client_id),
 score SMALLINT CHECK(score BETWEEN 1 AND 5), created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 token_hash TEXT NOT NULL UNIQUE, expires_at TIMESTAMPTZ NOT NULL, rated_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS admin_dialog_rating_client_v1 ON admin_dialog_rating_v1(client_id,rated_at DESC) WHERE score IS NOT NULL;
CREATE INDEX IF NOT EXISTS admin_dialog_unread_v1 ON admin_dialog_msg_v1(client_id,id) WHERE role='user';
CREATE TABLE IF NOT EXISTS admin_dialog_reply_v1 (
 id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, created_by TEXT NOT NULL
);
"""
CID=re.compile(r"(?:user|acc)_[a-z0-9]{4,24}")
MEDIA=re.compile(r"data:(image/(?:jpeg|png|webp|gif)|audio/(?:ogg|webm|mpeg|mp4|wav));base64,([A-Za-z0-9+/=]+)")
STATES={"socket":"Передано в соединение","stored":"Сохранено для клиента","unknown":"Результат неизвестен","pending":"Отправка"}
MAX_BODY=8*1024*1024

def valid_cid(value):
    return isinstance(value,str) and CID.fullmatch(value) is not None

def payload(value):
    if not isinstance(value,str) or not value.strip() or len(value)>MAX_BODY:
        raise ValueError("message")
    if value.startswith("data:"):
        m=MEDIA.fullmatch(value)
        if not m:
            raise ValueError("media")
        try:
            raw=base64.b64decode(m[2],validate=True)
        except (ValueError,binascii.Error):
            raise ValueError("media")
        if not raw or len(raw)>6*1024*1024:
            raise ValueError("media size")
        return value
    if len(value)>3000 or value.strip().startswith(("SYSTEM_","CLIENT_","data:")):
        raise ValueError("message")
    return value.strip()

def message_row(r):
    return {"id":r["id"],"role":r["role"],"actor":r["actor"],"text":r["preview"],
            "media":r["media"],"state":r["state"],"read_at":r["read_at"].isoformat() if r["read_at"] else None,"at":r["created_at"].isoformat()}

MSG_COLS="""id,role,actor,CASE WHEN body LIKE 'data:%' THEN NULL ELSE body END AS preview,
 CASE WHEN body LIKE 'data:image/%' THEN 'photo' WHEN body LIKE 'data:audio/%' THEN 'voice'
 WHEN body LIKE 'data:%' THEN 'other' ELSE NULL END AS media,state,read_at,created_at"""

class OperatorChat:
    def __init__(self,pool_getter,connections,deliver,db_ready,account_id,deliver_tagged=None,site_account_id=None):
        self.pool_getter=pool_getter
        self.connections=connections
        self.deliver=deliver
        self.deliver_tagged=deliver_tagged
        self.db_ready=db_ready
        self.account_id=account_id
        self.site_account_id=site_account_id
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

    def verified(self,client_id,email):
        if not email or not client_id.startswith("acc_"):
            return None
        if self.account_id(email)==client_id or (self.site_account_id and self.site_account_id(email)==client_id):
            return email
        return None

    async def remember_account(self,cid,email):
        """Remember a verified account on reconnect to an existing conversation."""
        email=self.verified(cid,email)
        if not email:
            return
        pool=await self.pool()
        async with pool.acquire(timeout=3) as con:
            if not await self.known(con,cid):
                return
            await con.execute("""INSERT INTO admin_dialog_v1(client_id,verified_email)
                VALUES($1,$2) ON CONFLICT(client_id) DO UPDATE
                SET verified_email=COALESCE(admin_dialog_v1.verified_email,EXCLUDED.verified_email)""",cid,email,timeout=3)

    async def capture(self,client_id,body,role="user",email=None,actor="",state="received",geo=None):
        if not valid_cid(client_id) or not isinstance(body,str) or len(body)>MAX_BODY:
            return
        email=self.verified(client_id,email)
        pool=await self.pool()
        async with pool.acquire(timeout=3) as con:
            async with con.transaction():
                await con.execute("""INSERT INTO admin_dialog_v1(client_id,verified_email)
                    VALUES($1,$2) ON CONFLICT(client_id) DO UPDATE SET
                    verified_email=COALESCE(EXCLUDED.verified_email,admin_dialog_v1.verified_email),
                    stage=CASE WHEN $3='user' THEN 'open' ELSE admin_dialog_v1.stage END,updated_at=now()""",client_id,email,role)
                await con.execute("INSERT INTO admin_dialog_msg_v1(client_id,role,actor,body,state) VALUES($1,$2,$3,$4,$5)",client_id,role,actor,body,state)
                if role=="user" and geo and geo.get("country_code"):
                    await con.execute("UPDATE admin_dialog_v1 SET geo_country=$2,geo_city=$3,geo_country_code=$4,geo_at=now() WHERE client_id=$1",client_id,geo["country"],geo["city"],geo["country_code"])

    def capability(self,cid):
        c=self.connections().get(cid) or {}
        return c.get("operator_v1") is True

    def presence(self,cid):
        c=self.connections().get(cid) or {}
        return {"enhanced":c.get("operator_v1") is True,
                "typing":c.get("typing_until",0)>time.monotonic(),
                "timezone":c.get("timezone",""),"language":c.get("language","")}

    async def control(self,cid,ws,data):
        """Only fixed protocol frames, never draft text. Bound to the current socket."""
        if not data.startswith("SYSTEM_OP_"):
            return False
        c=self.connections().get(cid)
        if not c or c.get("ws") is not ws:
            return True
        now=time.monotonic()
        if data=="SYSTEM_OP_HELLO:1":
            c["operator_v1"]=True
            return True
        if not c.get("operator_v1"):
            return True
        if data in ("SYSTEM_OP_TYPING:1","SYSTEM_OP_TYPING:0"):
            if data.endswith(":0"):
                c["typing_until"]=0
            elif now-c.get("last_typing",0)>=2:
                c["typing_until"]=now+6
                c["last_typing"]=now
            return True
        if data.startswith("SYSTEM_OP_CONTEXT:") and len(data)<=180 and not c.get("context_seen"):
            parts=data.split(":",1)[1].split("|")
            if len(parts)==2 and re.fullmatch(r"[A-Za-z0-9_+/\-]{1,80}",parts[0]) and re.fullmatch(r"[A-Za-z0-9\-]{1,35}",parts[1]):
                c["timezone"],c["language"]=parts
                c["context_seen"]=True
            return True
        if data.startswith("SYSTEM_OP_READ:") and len(data)<=100:
            parts=data.split(":")
            if len(parts)!=3 or not parts[1].isdigit():
                return True
            ident=int(parts[1])
            receipts=c.get("operator_receipts",{})
            expected=receipts.get(ident)
            if not expected or expected[1]<now or not secrets.compare_digest(expected[0],parts[2]):
                return True
            try:
                pool=await self.pool()
                async with pool.acquire(timeout=2) as con:
                    await con.execute("UPDATE admin_dialog_msg_v1 SET read_at=COALESCE(read_at,now()) WHERE client_id=$1 AND id=$2 AND role='operator'",cid,ident,timeout=3)
                receipts.pop(ident,None)
            except Exception:
                pass
            return True
        return True

    async def invite_rating(self,cid,ws):
        """One optional, short-lived rating link per negotiated closing connection."""
        c=self.connections().get(cid)
        if not c or c.get("ws") is not ws or not c.get("operator_v1") or c.get("rating_invited"):
            return
        c["rating_invited"]=True
        try:
            pool=await self.pool()
            token=secrets.token_urlsafe(32)
            digest=hashlib.sha256(token.encode()).hexdigest()
            async with pool.acquire(timeout=2) as con:
                # Only conversations with actual messages can request feedback.
                row=await con.fetchval("""INSERT INTO admin_dialog_rating_v1(client_id,token_hash,expires_at)
                    SELECT $1,$2,now()+interval '30 minutes'
                    WHERE EXISTS (SELECT 1 FROM admin_dialog_msg_v1 WHERE client_id=$1 AND role='user')
                    RETURNING id""",cid,digest,timeout=3)
            if row:
                await asyncio.wait_for(ws.send_text("SYSTEM_OP_RATE:"+token),timeout=2)
        except Exception:
            # Feedback must not prevent closing the old chat.
            pass

    async def known(self,con,cid):
        if await con.fetchval("SELECT 1 FROM admin_dialog_v1 WHERE client_id=$1",cid):
            return True
        # Prior notifications identify a real conversation, but do not prove an account identity.
        if await con.fetchval("SELECT to_regclass('public.admin_support_alerts') IS NOT NULL"):
            if await con.fetchval("SELECT 1 FROM admin_support_alerts WHERE client_id=$1 LIMIT 1",cid):
                return True
        # Old cabinet conversations predate the operator journal.
        if await con.fetchval("SELECT to_regclass('public.support_msgs') IS NOT NULL"):
            return bool(await con.fetchval("SELECT 1 FROM support_msgs WHERE client_id=$1 LIMIT 1",cid))
        return False

    def online(self,cid):
        return cid in self.connections()

    def current_email(self,cid):
        return self.verified(cid,(self.connections().get(cid) or {}).get("email"))

    def contact_hint(self,cid):
        # Legacy HELLO is an assertion, not proof of account ownership.
        value=(self.connections().get(cid) or {}).get("email","")
        if cid.startswith("user_") and isinstance(value,str) and re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,120}",value):
            return value
        return None

def install(app,check_admin,pool_getter,connections,deliver,db_ready,account_id,deliver_tagged=None,site_account_id=None):
    service=OperatorChat(pool_getter,connections,deliver,db_ready,account_id,deliver_tagged,site_account_id)
    def err(message,status=400):
        return JSONResponse({"ok":False,"error":message},status_code=status)
    def denied():
        return err("Войдите в админку",401)
    def unavailable():
        return err("Диалоги временно недоступны",503)

    @app.post("/api/support/operator-rating")
    async def submit_rating(request:Request):
        # Public endpoint, authorized by an opaque, one-use invitation sent only to the live socket.
        try:
            raw=await request.body()
            if len(raw)>512: raise ValueError()
            import json
            data=json.loads(raw)
            token=data.get("token")
            score=data.get("score")
            if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",token) or type(score) is not int or not 1<=score<=5: raise ValueError()
        except (ValueError,TypeError,AttributeError): return err("Некорректная оценка")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=2) as con:
                digest=hashlib.sha256(token.encode()).hexdigest()
                row=await con.fetchrow("""UPDATE admin_dialog_rating_v1 SET score=$2,rated_at=now()
                    WHERE token_hash=$1 AND score IS NULL AND expires_at>now() RETURNING id""",digest,score,timeout=3)
                if row: return {"ok":True}
                prior=await con.fetchrow("SELECT score FROM admin_dialog_rating_v1 WHERE token_hash=$1 AND expires_at>now()",digest,timeout=3)
                if prior and prior["score"]==score: return {"ok":True}
            return err("Приглашение недоступно или оценка уже сохранена",409)
        except Exception: return unavailable()

    @app.post("/api/admin/dialogs/recover-accounts")
    async def recover_accounts(request:Request):
        if not check_admin(request): return denied()
        if getattr(request.state,"admin_role","owner")!="owner": return err("Только владелец",403)
        try:
            data=await request.json()
            cursor=data.get("cursor","")
            if not isinstance(cursor,str) or len(cursor)>320: return err("Курсор")
        except (ValueError,AttributeError,TypeError): return err("Курсор")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                users=await con.fetch("SELECT email FROM users WHERE email>$1 ORDER BY email LIMIT 201",cursor,timeout=5)
                batch=users[:200]
                identities={}
                for u in batch:
                    email=u["email"]
                    if not email: continue
                    for cid in (service.account_id(email),service.site_account_id(email) if service.site_account_id else None):
                        if valid_cid(cid) and service.verified(cid,email):
                            identities[cid]=email
                restored=0
                if identities:
                    ids=list(identities)
                    emails=list(identities.values())
                    # Only known conversations and server-derived IDs; never create chats for users who did not contact support.
                    async with con.transaction():
                        rows=await con.fetch("""UPDATE admin_dialog_v1 d SET verified_email=x.email
                            FROM unnest($1::text[],$2::text[]) x(cid,email)
                            WHERE d.client_id=x.cid AND d.verified_email IS DISTINCT FROM x.email
                            RETURNING d.client_id""",ids,emails,timeout=5)
                        restored+=len(rows)
                        if await con.fetchval("SELECT to_regclass('public.support_msgs') IS NOT NULL"):
                            rows=await con.fetch("""INSERT INTO admin_dialog_v1(client_id,verified_email,updated_at)
                                SELECT x.cid,x.email,m.at FROM unnest($1::text[],$2::text[]) x(cid,email)
                                JOIN LATERAL (SELECT MAX(created_at) AS at FROM support_msgs WHERE client_id=x.cid) m ON m.at IS NOT NULL
                                ON CONFLICT(client_id) DO NOTHING RETURNING client_id""",ids,emails,timeout=5)
                            restored+=len(rows)
                        if await con.fetchval("SELECT to_regclass('public.admin_support_alerts') IS NOT NULL"):
                            rows=await con.fetch("""INSERT INTO admin_dialog_v1(client_id,verified_email,updated_at)
                                SELECT x.cid,x.email,MAX(a.created_at) FROM unnest($1::text[],$2::text[]) x(cid,email)
                                JOIN admin_support_alerts a ON a.client_id=x.cid GROUP BY x.cid,x.email
                                ON CONFLICT(client_id) DO NOTHING RETURNING client_id""",ids,emails,timeout=5)
                            restored+=len(rows)
            return {"ok":True,"scanned":len(batch),"restored":restored,
                    "next_cursor":batch[-1]["email"] if len(users)>200 else None}
        except Exception:
            return unavailable()

    @app.get("/api/admin/dialogs")
    async def dialogs(request:Request,q:str="",stage:str="",page:int=1,filter:str=""):
        if not check_admin(request): return denied()
        q=q.strip().lower()[:120]
        if stage not in ("","open","resolved") or filter not in ("","unread","mine","urgent","unassigned"): return err("Фильтр")
        actor=getattr(request.state,"admin_actor","owner")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                # Include prior notification history without copying customer messages.
                old=await con.fetchval("SELECT to_regclass('public.admin_support_alerts') IS NOT NULL")
                source="""SELECT client_id,verified_email,stage,updated_at,priority,assigned_to,read_through FROM admin_dialog_v1"""
                if old:
                    source+=""" UNION ALL SELECT a.client_id,NULL,'open',MAX(a.created_at),'normal','',0::bigint
                        FROM admin_support_alerts a WHERE NOT EXISTS (SELECT 1 FROM admin_dialog_v1 d WHERE d.client_id=a.client_id)
                        GROUP BY a.client_id"""
                where="""($1='' OR position($1 in lower(client_id))>0 OR position($1 in lower(COALESCE(verified_email,'')))>0) AND ($2='' OR stage=$2) AND ($3='' OR ($3='mine' AND assigned_to=$4) OR ($3='urgent' AND priority='urgent') OR ($3='unassigned' AND assigned_to='') OR ($3='unread' AND EXISTS(SELECT 1 FROM admin_dialog_msg_v1 m WHERE m.client_id=x.client_id AND m.role='user' AND m.id>x.read_through)))"""
                count=await con.fetchval("SELECT COUNT(*) FROM ("+source+") x WHERE "+where,q,stage,filter,actor,timeout=5)
                page=min(max(1,page),max(1,(count+29)//30))
                rows=await con.fetch("""SELECT s.*,m.role,m.preview,m.media,(SELECT COUNT(*) FROM admin_dialog_msg_v1 u WHERE u.client_id=s.client_id AND u.role='user' AND u.id>s.read_through) AS unread FROM (SELECT * FROM ("""+source+""") x WHERE """+where+"""
                    ORDER BY (priority='urgent') DESC,updated_at DESC,client_id LIMIT 30 OFFSET $5) s LEFT JOIN LATERAL
                    (SELECT role,CASE WHEN body LIKE 'data:%' THEN NULL ELSE left(body,120) END AS preview,
                     body LIKE 'data:%' AS media FROM admin_dialog_msg_v1 WHERE client_id=s.client_id ORDER BY id DESC LIMIT 1) m ON TRUE
                     ORDER BY (s.priority='urgent') DESC,s.updated_at DESC,s.client_id""",q,stage,filter,actor,(page-1)*30,timeout=5)
            return {"ok":True,"page":page,"limit":30,"total":count,"items":[{"client_id":r["client_id"],"email":service.current_email(r["client_id"]) or r["verified_email"],"stage":r["stage"],"online":service.online(r["client_id"]),"at":r["updated_at"].isoformat(),"preview":r["preview"],"media":r["media"],"role":r["role"],"unread":r["unread"],"priority":r["priority"],"assigned_to":r["assigned_to"]} for r in rows]}
        except Exception:
            return unavailable()

    @app.get("/api/admin/dialogs/detail")
    async def detail(request:Request,client_id:str,before:int=0,after:int=0,profile:bool=True):
        if not check_admin(request): return denied()
        if not valid_cid(client_id) or not 0<=before<=9223372036854775807 or not 0<=after<=9223372036854775807 or (before and after): return err("Идентификатор или курсор")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await service.known(con,client_id): return err("Диалог не найден",404)
                d=await con.fetchrow("SELECT * FROM admin_dialog_v1 WHERE client_id=$1",client_id)
                email=service.current_email(client_id) or (d["verified_email"] if d else None)
                email=service.verified(client_id,email)
                order="ASC" if after else "DESC"
                rows=await con.fetch("SELECT "+MSG_COLS+" FROM admin_dialog_msg_v1 WHERE client_id=$1 AND ($2::bigint=0 OR id<$2) AND ($3::bigint=0 OR id>$3) ORDER BY id "+order+" LIMIT 51",client_id,before,after,timeout=5)
                receipts=await con.fetch("SELECT id,read_at FROM admin_dialog_msg_v1 WHERE client_id=$1 AND role='operator' AND read_at IS NOT NULL ORDER BY id DESC LIMIT 100",client_id,timeout=5)
                rating=await con.fetchrow("SELECT score,rated_at FROM admin_dialog_rating_v1 WHERE client_id=$1 AND score IS NOT NULL ORDER BY rated_at DESC LIMIT 1",client_id,timeout=3) if profile else None
                account_profile=None
                related_dialogs=[]
                if email and profile:
                    u=await con.fetchrow("""SELECT email,nick,credits,created_at,last_login,blocked,
                        (SELECT COALESCE(SUM(amount_rub),0) FROM payments p WHERE p.email=u.email) AS paid
                        FROM users u WHERE email=$1""",email,timeout=5)
                    if u:
                        account_profile={"email":u["email"],"nick":u["nick"],"credits":u["credits"],"paid":float(u["paid"]),
                                 "blocked":bool(u["blocked"]),"registered":u["created_at"].isoformat() if u["created_at"] else None,
                                 "last_login":u["last_login"].isoformat() if u["last_login"] else None}
                        candidates=[(service.account_id(email),"Личный кабинет")]
                        if service.site_account_id:
                            candidates.append((service.site_account_id(email),"Поддержка сайта"))
                        for cid,label in candidates:
                            if cid!=client_id and await service.known(con,cid):
                                related_dialogs.append({"client_id":cid,"label":label})
            return {"ok":True,"client_id":client_id,"online":service.online(client_id),"profile":account_profile,"related_dialogs":related_dialogs,"contact_hint":service.contact_hint(client_id),"presence":service.presence(client_id),
                    "receipts":[{"id":r["id"],"read_at":r["read_at"].isoformat()} for r in receipts],
                    "rating":{"score":rating["score"],"at":rating["rated_at"].isoformat()} if rating else None,
                    "geo":{"country":d["geo_country"],"city":d["geo_city"],"country_code":d["geo_country_code"],"at":d["geo_at"].isoformat(),"source":"db-ip"} if d and d["geo_at"] else None,
                    "stage":d["stage"] if d else "open","version":d["version"] if d else 0,
                    "reported_place":d["reported_place"] if d else "","note":d["note"] if d else "",
                    "priority":d["priority"] if d else "normal","assigned_to":d["assigned_to"] if d else "",
                    "more":len(rows)>50,"items":[message_row(r) for r in (rows[:50] if after else list(reversed(rows[:50])))]}
        except Exception:
            return unavailable()

    @app.get("/api/admin/dialogs/history")
    async def history(request:Request,client_id:str,before:int=0):
        if not check_admin(request): return denied()
        if not valid_cid(client_id) or not 0<=before<=9223372036854775807: return err("Курсор")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await service.known(con,client_id): return err("Диалог не найден",404)
                rows=await con.fetch("""SELECT id,role,CASE WHEN payload LIKE 'data:%' THEN NULL ELSE left(payload,4000) END AS text,
                    payload LIKE 'data:%' AS media,created_at FROM support_msgs WHERE client_id=$1 AND ($2::bigint=0 OR id<$2)
                    ORDER BY id DESC LIMIT 51""",client_id,before,timeout=5)
            return {"ok":True,"more":len(rows)>50,"items":[{"id":r["id"],"role":r["role"],"text":r["text"],"media":r["media"],"at":r["created_at"].isoformat()} for r in reversed(rows[:50])]}
        except Exception:
            return unavailable()

    @app.get("/api/admin/dialogs/media")
    async def media(request:Request,client_id:str,id:int):
        if not check_admin(request): return denied()
        if not valid_cid(client_id) or not 0<id<=9223372036854775807: return err("Идентификатор")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                value=await con.fetchval("SELECT body FROM admin_dialog_msg_v1 WHERE client_id=$1 AND id=$2",client_id,id)
            if not value or not MEDIA.fullmatch(value): return err("Вложение недоступно",404)
            return {"ok":True,"data":value}
        except Exception:
            return unavailable()

    @app.post("/api/admin/dialogs/send")
    async def send(request:Request):
        if not check_admin(request): return denied()
        try:
            data=await request.json()
            cid=data.get("client_id")
            ident=uuid.UUID(str(data.get("request_id")))
            body=payload(data.get("body"))
            if not valid_cid(cid): raise ValueError()
        except (ValueError,TypeError,AttributeError):
            return err("Сообщение не принято")
        if not service.db_ready(): return unavailable()
        actor=getattr(request.state,"admin_actor","owner")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    if not await service.known(con,cid): return err("Диалог не найден",404)
                    await con.execute("""INSERT INTO admin_dialog_v1(client_id,verified_email) VALUES($1,$2)
                        ON CONFLICT(client_id) DO UPDATE SET verified_email=COALESCE(EXCLUDED.verified_email,admin_dialog_v1.verified_email),updated_at=now()""",cid,service.current_email(cid))
                    d=await con.fetchrow("SELECT stage FROM admin_dialog_v1 WHERE client_id=$1 FOR UPDATE",cid)
                    if d["stage"]=="resolved": return err("Сначала откройте диалог повторно",409)
                    row=await con.fetchrow("""INSERT INTO admin_dialog_msg_v1(client_id,request_id,role,actor,body,state)
                        VALUES($1,$2,'operator',$3,$4,'pending') ON CONFLICT(request_id) DO NOTHING RETURNING id""",cid,ident,actor,body)
                    if row is None:
                        old=await con.fetchrow("SELECT id,client_id,body,state FROM admin_dialog_msg_v1 WHERE request_id=$1",ident)
                        if old["client_id"]!=cid or old["body"]!=body: return err("Идентификатор уже использован",409)
                        return {"ok":True,"id":old["id"],"state":old["state"],"replayed":True}
                    msg_id=row["id"]
            # Use exactly the existing Telegram-to-client bridge. Do not send to Telegram again.
            # No automatic retry: a crash between delivery and update has ambiguous outcome.
            try:
                online=await (service.deliver_tagged(cid,body,msg_id) if service.deliver_tagged else service.deliver(cid,body))
                state="socket" if online else "stored"
            except Exception:
                state="unknown"
            async with pool.acquire(timeout=3) as con:
                await con.execute("UPDATE admin_dialog_msg_v1 SET state=$2 WHERE id=$1",msg_id,state)
            return {"ok":True,"id":msg_id,"state":state}
        except Exception:
            return unavailable()

    @app.post("/api/admin/dialogs/workflow")
    async def workflow(request:Request):
        if not check_admin(request): return denied()
        try:
            data=await request.json()
            cid=data.get("client_id")
            stage=data.get("stage")
            note=data.get("note","")
            place=data.get("reported_place","")
            version=data.get("version")
            priority=data.get("priority")
            assigned=data.get("assigned_to")
            if priority is not None and priority not in ("normal","urgent"): raise ValueError()
            if assigned is not None and (not isinstance(assigned,str) or len(assigned)>40): raise ValueError()
            if not valid_cid(cid) or stage not in ("open","resolved") or not isinstance(note,str) or len(note)>4000 or not isinstance(place,str) or len(place)>160 or type(version) is not int or not 0<=version<2147483647: raise ValueError()
        except (ValueError,TypeError,AttributeError):
            return err("Проверьте статус, заметку и местоположение")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    if not await service.known(con,cid): return err("Диалог не найден",404)
                    await con.execute("INSERT INTO admin_dialog_v1(client_id,verified_email) VALUES($1,$2) ON CONFLICT DO NOTHING",cid,service.current_email(cid))
                    if assigned not in (None,"","owner"):
                        if not await con.fetchval("SELECT to_regclass('public.admin_staff_v1') IS NOT NULL") or not await con.fetchval("SELECT 1 FROM admin_staff_v1 WHERE login=$1 AND role='support' AND enabled",assigned):
                            return err("Оператор недоступен")
                    row=await con.fetchrow("""UPDATE admin_dialog_v1 SET stage=$2,note=$3,reported_place=$4,priority=COALESCE($6,priority),assigned_to=COALESCE($7,assigned_to),version=version+1,updated_at=now()
                        WHERE client_id=$1 AND version=$5 RETURNING version""",cid,stage,note.strip(),place.strip(),version,priority,assigned)
            if not row:return err("Карточка изменена другим оператором. Обновите её.",409)
            return {"ok":True,"version":row["version"]}
        except Exception:
            return unavailable()
    @app.get("/api/admin/dialogs/search")
    async def search(request:Request,q:str="",client_id:str="",before:int=0):
        if not check_admin(request): return denied()
        q=q.strip()
        if not 2<=len(q)<=120 or (client_id and not valid_cid(client_id)) or not 0<=before<=9223372036854775807:
            return err("Введите от 2 до 120 символов")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                rows=await con.fetch("""SELECT m.id,m.client_id,m.role,m.actor,left(m.body,600) AS text,m.created_at,d.verified_email
                    FROM admin_dialog_msg_v1 m JOIN admin_dialog_v1 d ON d.client_id=m.client_id
                    WHERE ($1='' OR m.client_id=$1) AND ($2::bigint=0 OR m.id<$2)
                    AND m.body NOT LIKE 'data:%' AND position(lower($3) in lower(m.body))>0
                    ORDER BY m.id DESC LIMIT 31""",client_id,before,q,timeout=5)
            return {"ok":True,"more":len(rows)>30,"items":[{"id":r["id"],"client_id":r["client_id"],"email":r["verified_email"],"role":r["role"],"actor":r["actor"],"text":r["text"],"at":r["created_at"].isoformat()} for r in rows[:30]]}
        except Exception: return unavailable()

    @app.get("/api/admin/dialogs/metrics")
    async def metrics(request:Request,days:int=7):
        if not check_admin(request): return denied()
        if days not in (1,7,30): return err("Период")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                overview=await con.fetchrow("""SELECT COUNT(*) FILTER (WHERE stage='open') AS opened,
                    COUNT(*) FILTER (WHERE stage='resolved') AS resolved,
                    COUNT(*) FILTER (WHERE stage='open' AND assigned_to='') AS unassigned,
                    COUNT(*) FILTER (WHERE stage='open' AND priority='urgent') AS urgent
                    FROM admin_dialog_v1""",timeout=5)
                totals=await con.fetchrow("""SELECT COUNT(*) FILTER (WHERE role='user') AS incoming,
                    COUNT(*) FILTER (WHERE role='operator') AS outgoing,
                    COUNT(DISTINCT client_id) AS active_dialogs
                    FROM admin_dialog_msg_v1 WHERE created_at>=now()-$1::int*interval '1 day'""",days,timeout=5)
                feedback=await con.fetchrow("SELECT COUNT(*) AS count,AVG(score)::float AS average FROM admin_dialog_rating_v1 WHERE rated_at>=now()-$1::int*interval '1 day'",days,timeout=5)
                rows=await con.fetch("""SELECT actor,COUNT(*) AS replies,COUNT(DISTINCT client_id) AS dialogs,
                    COUNT(*) FILTER (WHERE state IN ('unknown','pending')) AS uncertain
                    FROM admin_dialog_msg_v1 WHERE role='operator' AND created_at>=now()-$1::int*interval '1 day'
                    GROUP BY actor ORDER BY replies DESC,actor LIMIT 101""",days,timeout=5)
            return {"ok":True,"days":days,"overview":dict(overview),"totals":dict(totals),"feedback":dict(feedback),"operators":[dict(r) for r in rows]}
        except Exception: return unavailable()

    @app.post("/api/admin/dialogs/close-live")
    async def close_live(request:Request):
        if not check_admin(request): return denied()
        try:
            data=await request.json()
            cid=data.get("client_id")
            if not valid_cid(cid): raise ValueError()
        except (ValueError,TypeError,AttributeError): return err("Диалог")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await service.known(con,cid): return err("Диалог не найден",404)
            connection=service.connections().get(cid)
            if not connection: return err("Клиент не в сети. Можно отметить обращение решённым.",409)
            ws=connection["ws"]
            # Use the existing Telegram /close protocol, never close a newer replacement socket.
            await service.invite_rating(cid,ws)
            await asyncio.wait_for(ws.send_text("SYSTEM_CLOSE_DIALOG"),timeout=3)
            try:
                await asyncio.wait_for(ws.close(),timeout=3)
            except Exception:
                pass
            if service.connections().get(cid) is connection:
                service.connections().pop(cid,None)
            return {"ok":True,"state":"close_sent"}
        except Exception: return err("Не удалось подтвердить отправку команды завершения",503)

    @app.post("/api/admin/dialogs/read")
    async def read(request:Request):
        if not check_admin(request): return denied()
        try:
            data=await request.json()
            cid=data.get("client_id")
            through=data.get("through")
            if not valid_cid(cid) or type(through) is not int or not 0<through<=9223372036854775807: raise ValueError()
        except (ValueError,TypeError,AttributeError): return err("Курсор")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                # Bound cursor to an existing message of this conversation, never clear newer arrivals.
                if not await con.fetchval("SELECT 1 FROM admin_dialog_msg_v1 WHERE client_id=$1 AND id=$2",cid,through): return err("Сообщение не найдено",404)
                await con.execute("UPDATE admin_dialog_v1 SET read_through=GREATEST(read_through,$2) WHERE client_id=$1",cid,through)
                return {"ok":True}
        except Exception: return unavailable()

    @app.get("/api/admin/dialogs/operators")
    async def operators(request:Request):
        if not check_admin(request): return denied()
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                rows=await con.fetch("SELECT login,display_name FROM admin_staff_v1 WHERE enabled AND role='support' ORDER BY display_name LIMIT 100") if await con.fetchval("SELECT to_regclass('public.admin_staff_v1') IS NOT NULL") else []
            return {"ok":True,"items":[{"login":"owner","name":"Владелец"}]+[{"login":r["login"],"name":r["display_name"]} for r in rows]}
        except Exception: return unavailable()

    @app.get("/api/admin/dialogs/replies")
    async def replies(request:Request):
        if not check_admin(request): return denied()
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                rows=await con.fetch("SELECT id,title,body FROM admin_dialog_reply_v1 ORDER BY id LIMIT 100")
            return {"ok":True,"items":[dict(r) for r in rows]}
        except Exception: return unavailable()

    @app.post("/api/admin/dialogs/replies")
    async def add_reply(request:Request):
        if not check_admin(request): return denied()
        try:
            data=await request.json()
            title=data.get("title","")
            body=payload(data.get("body"))
            if not isinstance(title,str) or not 1<=len(title.strip())<=80 or body.startswith("data:"): raise ValueError()
        except (ValueError,TypeError,AttributeError): return err("Название и текст ответа")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    await con.execute("SELECT pg_advisory_xact_lock(601263140)")
                    if await con.fetchval("SELECT COUNT(*) FROM admin_dialog_reply_v1")>=100: return err("Лимит 100 быстрых ответов",409)
                    ident=await con.fetchval("INSERT INTO admin_dialog_reply_v1(title,body,created_by) VALUES($1,$2,$3) RETURNING id",title.strip(),body,getattr(request.state,"admin_actor","owner"))
            return {"ok":True,"id":ident}
        except Exception: return unavailable()

    @app.post("/api/admin/dialogs/replies/delete")
    async def delete_reply(request:Request):
        if not check_admin(request): return denied()
        try:
            data=await request.json()
            ident=data.get("id")
            if type(ident) is not int or not 0<ident<=9223372036854775807: raise ValueError()
        except (ValueError,TypeError,AttributeError): return err("Идентификатор")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                found=await con.fetchval("DELETE FROM admin_dialog_reply_v1 WHERE id=$1 RETURNING id",ident)
            return {"ok":True} if found else err("Ответ не найден",404)
        except Exception: return unavailable()

    return service
