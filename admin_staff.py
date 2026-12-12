"""Staff authentication and explicit admin permissions. No access to public APIs."""
import asyncio
import hashlib
import hmac
import re
import secrets
from fastapi import Request
from fastapi.responses import JSONResponse

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_staff_v1 (
 login TEXT PRIMARY KEY, display_name TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('support','moderator','finance')),
 password_hash TEXT NOT NULL, enabled BOOLEAN NOT NULL DEFAULT TRUE
);
ALTER TABLE admin_sessions_v1 ADD COLUMN IF NOT EXISTS staff_login TEXT;
ALTER TABLE admin_action_log_v1 ADD COLUMN IF NOT EXISTS actor TEXT NOT NULL DEFAULT 'owner';
CREATE TABLE IF NOT EXISTS admin_staff_login_limit_v1 (
 bucket TEXT PRIMARY KEY, attempts INTEGER NOT NULL, window_start TIMESTAMPTZ NOT NULL
);
"""
ROLES = {
    "support": {("GET","/api/admin/support/cases"),("POST","/api/admin/support/workflow"),
                ("GET","/api/admin/dialogs"),("GET","/api/admin/dialogs/detail"),("GET","/api/admin/dialogs/history"),("GET","/api/admin/dialogs/media"),
                ("POST","/api/admin/dialogs/send"),("POST","/api/admin/dialogs/workflow"),("POST","/api/admin/dialogs/read"),("POST","/api/admin/dialogs/close-live"),
                ("GET","/api/admin/dialogs/operators"),("GET","/api/admin/dialogs/replies"),("GET","/api/admin/dialogs/search")},
    "moderator": {("GET","/api/admin/forum"),("GET","/api/admin/hall"),
                  ("POST","/api/admin/forum/hide"),("POST","/api/admin/forum/comment/hide"),("POST","/api/admin/hall/hide")},
    "finance": {("GET","/api/admin/payments"),("GET","/api/admin/expenses"),("GET","/api/admin/model-costs")}
}
COMMON = {("GET","/api/admin/me"),("POST","/api/admin/logout")}
LOGIN_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{2,39}", re.ASCII)


def permitted(role, method, path):
    if role == "owner":
        return True
    path = path.rstrip("/")
    if (method,path) in COMMON or (method,path) in ROLES.get(role,set()):
        return True
    return role=="support" and method=="GET" and bool(re.fullmatch(r"/api/admin/support/case/[0-9a-fA-F-]{36}",path))


def password_hash(password, salt=None):
    if not isinstance(password,str) or not 12<=len(password)<=128:
        raise ValueError("password")
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),600000).hex()
    return salt+"$"+digest


def password_matches(password, stored):
    try:
        return hmac.compare_digest(password_hash(password,stored.split("$",1)[0]),stored)
    except (ValueError,TypeError,AttributeError):
        return False


def staff_fields(data):
    login=data.get("login","")
    name=data.get("name","")
    role=data.get("role","")
    if not isinstance(login,str) or not LOGIN_RE.fullmatch(login) or login=="owner":
        raise ValueError("login")
    if not isinstance(name,str) or not 1<=len(name.strip())<=80 or not isinstance(role,str) or role not in ROLES:
        raise ValueError("name or role")
    return login,name.strip(),role


def install_staff(app, security):
    def err(msg,status):
        return JSONResponse({"ok":False,"error":msg},status_code=status)

    @app.get("/api/admin/me")
    async def me(request: Request):
        return {"ok":True,"role":request.state.admin_role,"actor":request.state.admin_actor}

    @app.get("/api/admin/staff")
    async def staff(request: Request):
        try:
            pool=await security.pool()
            async with pool.acquire(timeout=3) as con:
                rows=await con.fetch("SELECT login,display_name,role,enabled FROM admin_staff_v1 ORDER BY login LIMIT 100")
            return {"ok":True,"items":[{"login":r["login"],"name":r["display_name"],"role":r["role"],"enabled":r["enabled"]} for r in rows]}
        except Exception:
            return err("Административная база недоступна",503)

    @app.post("/api/admin/staff")
    async def create_staff(request: Request):
        try:
            data=await request.json()
            login,name,role=staff_fields(data)
            hashed=await asyncio.to_thread(password_hash,data.get("password"))
        except (ValueError,TypeError,AttributeError):
            return err("Логин 3–40 латинских знаков, имя, роль, пароль 12–128 символов",400)
        try:
            pool=await security.pool()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    await con.execute("SELECT pg_advisory_xact_lock(601263120)")
                    if await con.fetchval("SELECT COUNT(*) FROM admin_staff_v1")>=100:
                        return err("Лимит 100 сотрудников",409)
                    row=await con.fetchval("INSERT INTO admin_staff_v1(login,display_name,role,password_hash) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING login",login,name,role,hashed)
            return {"ok":True} if row else err("Логин занят",409)
        except Exception:
            return err("Административная база недоступна",503)

    @app.post("/api/admin/staff/update")
    async def update_staff(request: Request):
        try:
            data=await request.json()
            login,name,role=staff_fields(data)
            enabled=data.get("enabled")
            if type(enabled) is not bool:
                raise ValueError()
            password=data.get("password","")
            hashed=await asyncio.to_thread(password_hash,password) if password else None
        except (ValueError,TypeError,AttributeError):
            return err("Проверьте имя, роль и новый пароль",400)
        try:
            pool=await security.pool()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    row=await con.fetchval("UPDATE admin_staff_v1 SET display_name=$2,role=$3,enabled=$4,password_hash=COALESCE($5,password_hash) WHERE login=$1 RETURNING login",login,name,role,enabled,hashed)
                    if row:
                        await con.execute("UPDATE admin_sessions_v1 SET revoked_at=now() WHERE staff_login=$1 AND revoked_at IS NULL",login)
            return {"ok":True} if row else err("Сотрудник не найден",404)
        except Exception:
            return err("Административная база недоступна",503)

    @app.post("/api/admin/staff/login")
    async def staff_login(request: Request):
        invalid=err("Неверный логин или пароль",401)
        try:
            data=await request.json()
            login=data.get("login","")
            password=data.get("password","")
            if not isinstance(login,str) or not LOGIN_RE.fullmatch(login) or not isinstance(password,str) or not 12<=len(password)<=128:
                return invalid
        except (ValueError,TypeError,AttributeError):
            return invalid
        try:
            pool=await security.pool()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    await con.execute("SELECT pg_advisory_xact_lock(601263121)")
                    await con.execute("DELETE FROM admin_staff_login_limit_v1 WHERE window_start<now()-interval '15 minutes'")
                    buckets=[("global",60),("user:"+login,5)]
                    for bucket,limit in buckets:
                        n=await con.fetchval("SELECT attempts FROM admin_staff_login_limit_v1 WHERE bucket=$1",bucket)
                        if n is not None and n>=limit:
                            return err("Слишком много попыток. Повторите через 15 минут.",429)
                    for bucket,_ in buckets:
                        await con.execute("INSERT INTO admin_staff_login_limit_v1(bucket,attempts,window_start) VALUES($1,1,now()) ON CONFLICT(bucket) DO UPDATE SET attempts=admin_staff_login_limit_v1.attempts+1",bucket)
                    row=await con.fetchrow("SELECT password_hash,enabled FROM admin_staff_v1 WHERE login=$1",login)
            dummy="0"*32+"$"+"0"*64
            verified=await asyncio.to_thread(password_matches,password,row["password_hash"] if row else dummy)
            if not row or not row["enabled"] or not verified:
                return invalid
            token=secrets.token_urlsafe(32)
            digest=hashlib.sha256(token.encode()).hexdigest()
            async with pool.acquire(timeout=3) as con:
                async with con.transaction():
                    current=await con.fetchrow("SELECT password_hash,enabled FROM admin_staff_v1 WHERE login=$1 FOR UPDATE",login)
                    if not current or not current["enabled"] or not hmac.compare_digest(current["password_hash"],row["password_hash"]):
                        return invalid
                    await con.execute("INSERT INTO admin_sessions_v1(token_hash,expires_at,staff_login) VALUES($1,now()+interval '12 hours',$2)",digest,login)
                    await con.execute("INSERT INTO admin_action_log_v1(session_ref,action,outcome,http_status,actor) VALUES($1,'/api/admin/staff/login','ok',200,$2)",digest[:16],login)
                    await con.execute("DELETE FROM admin_staff_login_limit_v1 WHERE bucket=$1","user:"+login)
            return {"ok":True,"token":token}
        except Exception:
            return err("Административная база недоступна",503)
