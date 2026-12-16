"""Оплаченная генерация, которую нельзя потерять при перезапуске.

Строка создаётся в той же транзакции, что и списание. Возврат переводит её
из open в refund_pending, а кредиты добавляет только переход pending → refunded.
Повторный вызов этот переход не выполняет.
"""

HOLD_DDL = """
CREATE TABLE IF NOT EXISTS generation_holds (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    kind TEXT NOT NULL,
    cost INTEGER NOT NULL CHECK (cost > 0),
    category TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'sync',
    provider_ref TEXT,
    model TEXT NOT NULL DEFAULT '',
    wait_seconds INTEGER NOT NULL DEFAULT 300,
    status TEXT NOT NULL,
    error TEXT,
    result_urls TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (kind IN ('chat', 'image', 'video', 'audio')),
    CHECK (status IN ('open', 'done', 'refund_pending', 'refunded'))
);
"""

_KINDS = {"chat", "image", "video", "audio"}


def _clean(row):
    kind = str(row.get("kind") or "")
    hold_id = str(row.get("id") or "")
    cost = int(row.get("cost") or 0)
    if kind not in _KINDS or not hold_id or len(hold_id) > 80 or cost <= 0:
        raise ValueError("некорректная оплаченная генерация")
    provider = str(row.get("provider") or "sync")
    if len(provider) > 40:
        raise ValueError("некорректный поставщик генерации")
    return hold_id, kind, cost, provider


async def insert_open(con, row):
    hold_id, kind, cost, provider = _clean(row)
    await con.execute(
        "INSERT INTO generation_holds(id, email, kind, cost, category, provider, model, wait_seconds, status) "
        "VALUES($1,$2,$3,$4,$5,$6,$7,$8,'open')",
        hold_id, row["email"], kind, cost, str(row.get("category") or kind)[:40], provider,
        str(row.get("model") or "")[:80], max(1, int(row.get("wait_seconds") or 300)),
    )


async def save_ref(pool, hold_id, provider_ref):
    """Записать номер операции. Пока задача open, новый номер заменяет предыдущий."""
    ref = str(provider_ref or "").strip()
    if not ref or len(ref) > 200:
        return False
    async with pool.acquire() as con:
        result = await con.execute(
            "UPDATE generation_holds SET provider_ref=$2, updated_at=now() "
            "WHERE id=$1 AND status='open'",
            hold_id, ref)
    return result == "UPDATE 1"


async def mark_done(pool, hold_id, urls=None):
    text = "\n".join(url for url in (urls or []) if isinstance(url, str) and url.startswith("http")) or None
    async with pool.acquire() as con:
        result = await con.execute(
            "UPDATE generation_holds SET status='done', result_urls=$2, updated_at=now() "
            "WHERE id=$1 AND status='open'",
            hold_id, text)
        if result == "UPDATE 1":
            return True
        status = await con.fetchval("SELECT status FROM generation_holds WHERE id=$1", hold_id)
    return status == "done"


async def fetch(pool, hold_id):
    async with pool.acquire() as con:
        row = await con.fetchrow(
            "SELECT id, email, kind, cost, category, provider, provider_ref, model, wait_seconds, "
            "status, error, result_urls, created_at FROM generation_holds WHERE id=$1",
            hold_id)
    return dict(row) if row else None


async def request_refund(pool, hold_id, reason):
    note = str(reason or "")[:200]
    async with pool.acquire() as con:
        row = await con.fetchrow(
            "UPDATE generation_holds SET status='refund_pending', error=$2, updated_at=now() "
            "WHERE id=$1 AND status='open' "
            "RETURNING id, email, kind, cost, category, status, error",
            hold_id, note)
        if row is None:
            row = await con.fetchrow(
                "SELECT id, email, kind, cost, category, status, error FROM generation_holds WHERE id=$1",
                hold_id)
    return dict(row) if row else None


async def commit_refund(pool, hold_id):
    """Вернуть кредиты один раз. Второй вызов видит status refunded и баланс не меняет."""
    async with pool.acquire() as con:
        async with con.transaction():
            row = await con.fetchrow(
                "UPDATE generation_holds SET status='refunded', updated_at=now() "
                "WHERE id=$1 AND status='refund_pending' "
                "RETURNING email, cost, category",
                hold_id)
            if row is None:
                state = await con.fetchval("SELECT status FROM generation_holds WHERE id=$1", hold_id)
                return state or "absent", None
            balance = await con.fetchval(
                "UPDATE users SET credits=credits+$2 WHERE email=$1 RETURNING credits",
                row["email"], int(row["cost"]))
            if balance is None:
                raise RuntimeError("пользователь не найден")
            await con.execute(
                "INSERT INTO transactions(email, delta, balance_after, kind, note, category) "
                "VALUES($1,$2,$3,'refund',$4,$5)",
                row["email"], int(row["cost"]), balance, "Возврат за неудачную генерацию", row["category"])
            return "refunded", int(balance)


async def unsettled(pool):
    async with pool.acquire() as con:
        rows = await con.fetch(
            "SELECT id, email, kind, cost, category, provider, provider_ref, model, wait_seconds, "
            "status, error, result_urls, created_at FROM generation_holds "
            "WHERE status IN ('open', 'refund_pending') ORDER BY created_at, id")
    return [dict(row) for row in rows]
