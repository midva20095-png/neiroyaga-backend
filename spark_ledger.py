"""Резерв и расчёт искры для новых текстовых моделей. Старые списания здесь не проходят."""
import json

import neon_text

DDL = """
ALTER TABLE users ADD COLUMN IF NOT EXISTS sparks SMALLINT NOT NULL DEFAULT 0 CHECK (sparks BETWEEN 0 AND 99);
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS delta_sparks SMALLINT NOT NULL DEFAULT 0 CHECK (delta_sparks BETWEEN -99 AND 99);
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS balance_sparks SMALLINT NOT NULL DEFAULT 0 CHECK (balance_sparks BETWEEN 0 AND 99);
CREATE TABLE IF NOT EXISTS neon_charge (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    model TEXT NOT NULL,
    held INT NOT NULL CHECK (held BETWEEN 1 AND 8000),
    paid INT CHECK (paid BETWEEN 0 AND held),
    facts JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS neon_one_open ON neon_charge (email) WHERE paid IS NULL;
ALTER TABLE neon_charge DROP CONSTRAINT IF EXISTS neon_charge_held_check;
ALTER TABLE neon_charge ADD CONSTRAINT neon_charge_held_check CHECK (held BETWEEN 1 AND 8000);
"""


class Revoked(Exception):
    pass


def _view(row):
    return neon_text.credit_view(row["credits"], row["sparks"])


async def _adjust(con, email, delta):
    return await con.fetchrow(
        "UPDATE users SET credits = ((credits::bigint * 100 + sparks::bigint + $2::bigint) / 100)::int, "
        "sparks = ((credits::bigint * 100 + sparks::bigint + $2::bigint) % 100)::smallint "
        "WHERE email=$1 AND credits::bigint * 100 + sparks::bigint + $2::bigint >= 0 "
        "RETURNING credits, sparks",
        email, int(delta))


async def sweep(pool):
    if pool is None:
        return
    async with pool.acquire() as con:
        rows = await con.fetch(
            "SELECT id FROM neon_charge WHERE paid IS NULL AND created_at < now() - interval '5 minutes' LIMIT 50")
    for row in rows:
        try:
            await settle(pool, row["id"], None)
        except Exception as exc:
            print(f"Искра · зависший резерв {row['id']}: {type(exc).__name__}")


def _book(model):
    import bratukha_text
    if model in bratukha_text.MODELS:
        return bratukha_text
    return neon_text


async def reserve(pool, email, charge_id, model, prompt, history, fx, expected_generation, extra=0):
    if pool is None:
        neon_text.fail("Не удалось подтвердить резерв. Проверьте баланс через несколько минут.")
    book = _book(model)
    _key, _spec = book._model(model)
    async with pool.acquire() as con:
        async with con.transaction():
            row = await con.fetchrow(
                "SELECT session_generation, credits, sparks FROM users WHERE email=$1 FOR UPDATE", email)
            if row is None:
                neon_text.fail("Аккаунт недоступен.")
            if expected_generation is not None and int(row["session_generation"] or 0) != int(expected_generation):
                raise Revoked()
            plan = book.budget(prompt, neon_text.turns_from_history(history), _view(row), fx, model, extra)
            try:
                await con.execute(
                    "INSERT INTO neon_charge(id, email, model, held, facts) VALUES($1,$2,$3,$4,$5::jsonb)",
                    charge_id, email, model, int(plan["hold"]),
                    json.dumps({"rate": fx.get("rate"), "day": fx.get("day"),
                                "maxOutputTokens": plan["maxOutputTokens"]}, ensure_ascii=False))
            except Exception as exc:
                if getattr(exc, "sqlstate", None) == "23505":
                    neon_text.fail("Предыдущий запрос ещё выполняется. Повторного списания нет.")
                raise
            updated = await _adjust(con, email, -int(plan["hold"]))
            if updated is None:
                neon_text.fail("Недостаточно кредитов. Пополните баланс.")
            plan["balance"] = _view(updated)
            return plan


async def settle(pool, charge_id, receipt):
    async with pool.acquire() as con:
        async with con.transaction():
            row = await con.fetchrow(
                "SELECT email, held, paid FROM neon_charge WHERE id=$1 FOR UPDATE", charge_id)
            if row is None:
                raise RuntimeError("резерв не найден")
            email = row["email"]
            if row["paid"] is not None:
                account = await con.fetchrow("SELECT credits, sparks FROM users WHERE email=$1", email)
                paid = int(row["paid"])
                return {"balance": _view(account), "cost": paid // 100 if paid % 100 == 0 else paid / 100}
            paid = 0
            if receipt:
                amount = int(receipt["amount"])
                if amount <= 0:
                    raise RuntimeError("пустая стоимость")
                paid = min(amount, int(row["held"]))
            account = await _adjust(con, email, int(row["held"]) - paid)
            if account is None:
                raise RuntimeError("баланс не сошёлся")
            facts = dict(receipt.get("facts") or {}) if receipt else {}
            if receipt:
                facts["calculated"] = int(receipt["amount"])
            await con.execute(
                "UPDATE neon_charge SET paid=$2, facts = facts || $3::jsonb WHERE id=$1",
                charge_id, paid, json.dumps(facts, ensure_ascii=False))
            if receipt:
                whole, part = divmod(paid, 100)
                await con.execute(
                    "INSERT INTO transactions(email, delta, balance_after, kind, note, category, delta_sparks, balance_sparks) "
                    "VALUES($1,$2,$3,'spend',$4,'chat',$5,$6)",
                    email, -whole, int(account["credits"]), str(receipt.get("note") or "")[:200],
                    -part, int(account["sparks"]))
            return {"balance": _view(account), "cost": paid // 100 if paid % 100 == 0 else paid / 100}
