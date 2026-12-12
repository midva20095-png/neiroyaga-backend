"""Admin-only CRM, recorded cash expenses and model costing scenarios."""
import asyncio
import datetime as dt
import uuid
from decimal import Decimal, InvalidOperation

from fastapi import Request
from fastapi.responses import JSONResponse

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_crm_v1 (
    email TEXT PRIMARY KEY,
    stage TEXT NOT NULL CHECK (stage IN ('new','active','followup','resolved')),
    notes TEXT NOT NULL DEFAULT '',
    follow_up DATE,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS admin_expenses_v1 (
    id UUID PRIMARY KEY,
    paid_on DATE NOT NULL,
    category TEXT NOT NULL,
    amount_rub NUMERIC(14,2) NOT NULL CHECK (amount_rub>0),
    description TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    voided_at TIMESTAMPTZ,
    void_reason TEXT
);
CREATE INDEX IF NOT EXISTS admin_expenses_date_v1 ON admin_expenses_v1(paid_on DESC);
CREATE TABLE IF NOT EXISTS admin_model_cost_v1 (
    model_id TEXT PRIMARY KEY,
    cost_rub NUMERIC(14,4) NOT NULL CHECK (cost_rub>=0),
    rub_per_credit NUMERIC(14,4) NOT NULL CHECK (rub_per_credit>=0),
    basis TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
STAGES = {"new", "active", "followup", "resolved"}
CATEGORIES = {"ai", "hosting", "payment_fee", "refund", "marketing", "tax", "other"}


def money(value, places=2, allow_zero=False):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or n < 0 or (not allow_zero and n == 0) or n > 100000000:
            raise ValueError()
        rounded = n.quantize(Decimal(1).scaleb(-places))
        if rounded != n:
            raise ValueError()
        return rounded
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Некорректная сумма")


def string(value, limit, required=False):
    if not isinstance(value, str):
        raise ValueError("Некорректный текст")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError("Проверьте обязательные поля и длину текста")
    return value


def date_value(value):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("Укажите дату")
    return dt.date.fromisoformat(value)


def expense_data(data):
    ident = uuid.UUID(string(data.get("id"), 36, True))
    paid = date_value(data.get("paid_on"))
    category = data.get("category")
    if category not in CATEGORIES:
        raise ValueError("Выберите категорию расходов")
    return (ident, paid, category, money(data.get("amount_rub")),
            string(data.get("description"), 240, True), string(data.get("source_ref"), 240, True))


def crm_data(data):
    stage = data.get("stage")
    if stage not in STAGES:
        raise ValueError("Выберите статус клиента")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0 or version > 2147483646:
        raise ValueError("Обновите карточку клиента")
    follow = data.get("follow_up")
    return stage, string(data.get("notes", ""), 4000), date_value(follow) if follow else None, version


def scenario(cost, rub_per_credit, credits):
    proceeds = Decimal(str(credits)) * rub_per_credit
    return {"estimated_revenue_rub": float(proceeds), "estimated_contribution_rub": float(proceeds-cost)}


class AdminBusiness:
    def __init__(self, pool_getter):
        self.pool_getter = pool_getter
        self.ready_pool = None
        self.lock = asyncio.Lock()

    async def pool(self):
        pool = self.pool_getter()
        if pool is None:
            raise RuntimeError("DB unavailable")
        if self.ready_pool is not pool:
            async with self.lock:
                if self.ready_pool is not pool:
                    async with pool.acquire(timeout=3) as con:
                        await con.execute(SCHEMA, timeout=5)
                    self.ready_pool = pool
        return pool


def install(app, check_admin, pool_getter, model_rows, load_models=None):
    service = AdminBusiness(pool_getter)

    def error(message, status=400):
        return JSONResponse({"ok": False, "error": message}, status_code=status)

    def denied():
        return error("Войдите в админку", 401)

    def unavailable():
        return error("Раздел временно недоступен", 503)

    def crm_row(row):
        return {"stage":row["stage"], "notes":row["notes"],
                "follow_up":row["follow_up"].isoformat() if row["follow_up"] else "",
                "version":row["version"], "updated_at":row["updated_at"].isoformat()}

    @app.get("/api/admin/crm")
    async def crm(request: Request, email: str):
        if not check_admin(request):
            return denied()
        email = email.strip().lower()
        try:
            pool = await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await con.fetchval("SELECT 1 FROM users WHERE email=$1",email):
                    return error("Клиент не найден",404)
                row = await con.fetchrow("SELECT * FROM admin_crm_v1 WHERE email=$1",email)
                stats = await con.fetchrow("""SELECT COUNT(*) FILTER(WHERE kind='spend') AS spend_ops,
                    COALESCE(-SUM(delta) FILTER(WHERE kind='spend'),0) AS spent,
                    COALESCE(SUM(delta) FILTER(WHERE kind='refund'),0) AS refunded,
                    COALESCE(SUM(delta) FILTER(WHERE kind='admin'),0) AS admin_delta
                    FROM transactions WHERE email=$1""",email)
                pay = await con.fetchrow("SELECT COUNT(*) AS n, MAX(created_at) AS last FROM payments WHERE email=$1",email)
            return {"ok":True,"profile":crm_row(row) if row else {"stage":"new","notes":"","follow_up":"","version":0,"updated_at":None},
                    "stats":{"spend_ops":int(stats["spend_ops"]),"spent":int(stats["spent"]),
                             "refunded":int(stats["refunded"]),"admin_delta":int(stats["admin_delta"]),
                             "payments":int(pay["n"]),"last_payment":pay["last"].isoformat() if pay["last"] else None}}
        except Exception:
            return unavailable()

    @app.post("/api/admin/crm")
    async def save_crm(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data = await request.json()
            email = string(data.get("email"),320,True).lower()
            stage, notes, follow, version = crm_data(data)
        except (ValueError,TypeError,AttributeError):
            return error("Проверьте статус, дату и заметку (до 4000 символов)")
        try:
            pool = await service.pool()
            async with pool.acquire(timeout=3) as con:
                if not await con.fetchval("SELECT 1 FROM users WHERE email=$1",email):
                    return error("Клиент не найден",404)
                if version == 0:
                    row = await con.fetchrow("""INSERT INTO admin_crm_v1(email,stage,notes,follow_up)
                       VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING *""",email,stage,notes,follow)
                else:
                    row = await con.fetchrow("""UPDATE admin_crm_v1 SET stage=$2,notes=$3,follow_up=$4,
                       version=version+1,updated_at=now() WHERE email=$1 AND version=$5 RETURNING *""",email,stage,notes,follow,version)
            if row is None:
                return error("Карточка изменена в другой сессии. Обновите её перед сохранением.",409)
            return {"ok":True,"profile":crm_row(row)}
        except Exception:
            return unavailable()

    @app.get("/api/admin/crm/followups")
    async def followups(request: Request):
        if not check_admin(request):
            return denied()
        try:
            pool = await service.pool()
            async with pool.acquire(timeout=3) as con:
                rows = await con.fetch("""SELECT c.email,c.stage,c.follow_up,u.nick FROM admin_crm_v1 c JOIN users u ON u.email=c.email
                  WHERE c.follow_up <= (now() AT TIME ZONE 'Europe/Moscow')::date AND c.stage <> 'resolved'
                  ORDER BY c.follow_up,c.email LIMIT 100""")
            return {"ok":True,"items":[{"email":r["email"],"nick":r["nick"],"stage":r["stage"],"follow_up":r["follow_up"].isoformat()} for r in rows]}
        except Exception:
            return unavailable()

    @app.get("/api/admin/expenses")
    async def expenses(request: Request, start: str, end: str, page: int=1):
        if not check_admin(request):
            return denied()
        try:
            first,last=date_value(start),date_value(end)
            if first>last or (last-first).days>3660 or last==dt.date.max:
                raise ValueError()
        except ValueError:
            return error("Проверьте период (не более 10 лет)")
        try:
            pool = await service.pool()
            async with pool.acquire(timeout=3) as con:
                incoming=await con.fetchrow("""SELECT COUNT(*) AS n,COALESCE(SUM(amount_rub),0) AS rub FROM payments
                  WHERE created_at >= ($1::date::timestamp AT TIME ZONE 'Europe/Moscow')
                    AND created_at < (($2::date+1)::timestamp AT TIME ZONE 'Europe/Moscow')""",first,last)
                totals=await con.fetchrow("""SELECT COUNT(*) AS n,COUNT(*) FILTER(WHERE voided_at IS NULL) AS active,
                  COALESCE(SUM(amount_rub) FILTER(WHERE voided_at IS NULL),0) AS rub
                  FROM admin_expenses_v1 WHERE paid_on BETWEEN $1 AND $2""",first,last)
                page=min(max(1,page),max(1,(totals["n"]+49)//50))
                rows=await con.fetch("""SELECT * FROM admin_expenses_v1 WHERE paid_on BETWEEN $1 AND $2
                  ORDER BY paid_on DESC,created_at DESC,id LIMIT 50 OFFSET $3""",first,last,(page-1)*50)
            return {"ok":True,"total":int(totals["n"]),"page":page,"limit":50,"income_rub":float(incoming["rub"]),
                    "payment_count":int(incoming["n"]),"expense_rub":float(totals["rub"]),
                    "recorded_difference_rub":float(incoming["rub"]-totals["rub"]),"expense_count":int(totals["active"]),
                    "items":[{"id":str(r["id"]),"paid_on":r["paid_on"].isoformat(),"category":r["category"],
                              "amount_rub":float(r["amount_rub"]),"description":r["description"],"source_ref":r["source_ref"],
                              "voided":bool(r["voided_at"]),"void_reason":r["void_reason"]} for r in rows]}
        except Exception:
            return unavailable()

    @app.post("/api/admin/expenses")
    async def add_expense(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data=await request.json()
            values=expense_data(data)
        except (ValueError,TypeError,AttributeError):
            return error("Укажите дату, категорию, сумму в рублях, описание и источник")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                row=await con.fetchrow("""INSERT INTO admin_expenses_v1(id,paid_on,category,amount_rub,description,source_ref)
                    VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING RETURNING id""",*values)
                if row is None:
                    old=await con.fetchrow("SELECT id,paid_on,category,amount_rub,description,source_ref FROM admin_expenses_v1 WHERE id=$1",values[0])
                    if old is None or tuple(old)!=values:
                        return error("Этот номер операции уже используется",409)
            return {"ok":True,"id":str(values[0])}
        except Exception:
            return unavailable()

    @app.post("/api/admin/expenses/void")
    async def void_expense(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data=await request.json()
            ident=uuid.UUID(string(data.get("id"),36,True))
            reason=string(data.get("reason"),240,True)
        except (ValueError,TypeError,AttributeError):
            return error("Укажите причину отмены")
        try:
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                row=await con.fetchval("UPDATE admin_expenses_v1 SET voided_at=now(),void_reason=$2 WHERE id=$1 AND voided_at IS NULL RETURNING id",ident,reason)
            return {"ok":True} if row else error("Запись уже отменена или не найдена",409)
        except Exception:
            return unavailable()

    @app.get("/api/admin/model-costs")
    async def model_costs(request: Request):
        if not check_admin(request):
            return denied()
        try:
            if load_models is not None:
                await load_models()
            models=model_rows()
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                saved={r["model_id"]:r for r in await con.fetch("SELECT * FROM admin_model_cost_v1")}
            items=[]
            for model in models:
                r=saved.get(model["id"])
                item={"id":model["id"],"name":model["name"],"source":model["source"],"credits":model["credits"],"cost":None}
                if r is not None:
                    item["cost"]={"cost_rub":float(r["cost_rub"]),"rub_per_credit":float(r["rub_per_credit"]),
                                  "basis":r["basis"],"updated_at":r["updated_at"].isoformat(),
                                  **scenario(r["cost_rub"],r["rub_per_credit"],model["credits"])}
                items.append(item)
            return {"ok":True,"items":items}
        except Exception:
            return unavailable()

    @app.post("/api/admin/model-costs")
    async def save_model_cost(request: Request):
        if not check_admin(request):
            return denied()
        try:
            data=await request.json()
            ident=string(data.get("id"),120,True)
            cost=money(data.get("cost_rub"),4,True)
            rate=money(data.get("rub_per_credit"),4,True)
            basis=string(data.get("basis"),400,True)
        except (ValueError,TypeError,AttributeError):
            return error("Укажите себестоимость, рубли за кредит и источник расчёта")
        try:
            if load_models is not None:
                await load_models()
            if ident not in {m["id"] for m in model_rows()}:
                return error("Модель не найдена",404)
            pool=await service.pool()
            async with pool.acquire(timeout=3) as con:
                await con.execute("""INSERT INTO admin_model_cost_v1(model_id,cost_rub,rub_per_credit,basis)
                   VALUES($1,$2,$3,$4) ON CONFLICT(model_id) DO UPDATE SET cost_rub=EXCLUDED.cost_rub,
                   rub_per_credit=EXCLUDED.rub_per_credit,basis=EXCLUDED.basis,updated_at=now()""",ident,cost,rate,basis)
            return {"ok":True}
        except Exception:
            return unavailable()

    return service
