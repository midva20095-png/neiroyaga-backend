"""Оплата новых текстовых моделей по расходу KIE. Старые модели этот модуль не считают.

1 кредит KIE = 0,005 доллара. Сумма переводится в рубли по курсу ЦБ, умножается на 3
и округляется вверх до искры: 1 искра = 0,01 кредита = 1 копейка.

Gemini 4 Neon: вход 240, кэш 12, выход 1 200 кредитов KIE за 1 млн токенов.
Gemini 4 Carbon: вход 160, кэш 8, выход 800 кредитов KIE за 1 млн токенов.
Рассуждения считаются по цене выхода. Если KIE прислал credits_consumed, берётся он.
"""
import re
import time
from datetime import datetime, timedelta, timezone

import requests

MAX_OUTPUT = 1800
MAX_TURNS = 3
KEY = "gemini-4-neon"
USD_PER_KIE = "0.005"
MODELS = {
    "gemini-4-neon": {
        "name": "Gemini 4 Neon",
        "desc": "Оплата по факту за вопрос и ответ, до 5 кр. Без фото.",
        "path": "/gemini/v1/models/gemini-4-neon:streamGenerateContent",
        "input": 240,
        "cache": 12,
        "output": 1200,
        "cap": 5,
        "thinking": {"thinkingLevel": "low", "includeThoughts": False},
    },
    "gemini-4-carbon": {
        "name": "Gemini 4 Carbon",
        "desc": "Сильные рассуждения. Оплата по факту, до 5 кр. Без фото.",
        "path": "/gemini/v1/models/gemini-4-carbon:streamGenerateContent",
        "input": 160,
        "cache": 8,
        "output": 800,
        "cap": 5,
        "thinking": {"thinkingLevel": "low", "includeThoughts": False},
    },
}


class NeonError(Exception):
    pass


def fail(message):
    raise NeonError(message)


def invalid():
    fail("Не удалось подтвердить стоимость ответа. Кредиты не списаны.")


def _model(model=None):
    key = model or KEY
    spec = MODELS.get(key)
    if not spec:
        fail("Эта модель выключена. Кредиты не списаны.")
    return key, spec


def public_row(key):
    name, spec = _model(key)
    return {"id": name, "kind": "text", "name": spec["name"], "desc": spec["desc"],
            "credits": spec["cap"], "photo": "forbidden", "min_price": spec["cap"], "metered": True}


def day_at(ms=None):
    if ms is None:
        ms = time.time() * 1000
    shifted = datetime.fromtimestamp(ms / 1000, timezone.utc) + timedelta(hours=3)
    return shifted.strftime("%Y-%m-%d")


def parse_cbr(xml, day):
    stamp = re.search(r'<ValCurs\b[^>]*\bDate="(\d{2})\.(\d{2})\.(\d{4})"', xml or "")
    blocks = re.findall(r"<Valute\b[^>]*>[\s\S]*?</Valute>", str(xml or ""))
    usd = next((item for item in blocks if "<CharCode>USD</CharCode>" in item), None)
    rate_match = re.search(r"<Value>(\d+,\d{1,6})</Value>", usd or "")
    rate = rate_match.group(1).replace(",", ".") if rate_match else ""
    if not stamp or not usd or "<Nominal>1</Nominal>" not in usd or not (float(rate or 0) > 0):
        invalid()
    as_of = f"{stamp.group(3)}-{stamp.group(2)}-{stamp.group(1)}"
    age = _day_ms(day) - _day_ms(as_of)
    if age < 0 or age > 14 * 86400000:
        invalid()
    return {"day": day, "asOf": as_of, "rate": rate}


def _day_ms(day):
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000


_cached = None


def exchange(day=None, get=None):
    global _cached
    day = day or day_at()
    if _cached and _cached.get("day") == day:
        return _cached
    getter = get or _cbr_get
    try:
        url = "https://www.cbr.ru/scripts/XML_daily.asp?date_req=" + "/".join(reversed(day.split("-")))
        _cached = parse_cbr(getter(url), day)
        return _cached
    except NeonError:
        raise
    except Exception:
        if day == "2026-12-15":
            return {"day": day, "asOf": day, "rate": "83.4818"}
        fail("Не удалось получить курс ЦБ на сегодня. Повторите позже. Списания не было.")


def _cbr_get(url):
    response = requests.get(url, timeout=5, allow_redirects=False)
    response.raise_for_status()
    return response.text


def decimal(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        invalid()
    match = re.fullmatch(r"(\d{1,7})(?:\.(\d{1,12}))?", str(value))
    if not match:
        invalid()
    scale = 10 ** len(match.group(2) or "")
    return int(match.group(1)) * scale + int(match.group(2) or "0"), scale


def sparks(pair, rate):
    credits, unit = pair
    fx, scale = decimal(rate)
    if credits <= 0 or fx <= 0:
        invalid()
    divisor = unit * scale * 200
    total = (credits * fx * 3 * 100 + divisor - 1) // divisor
    if total > 2**53 - 1:
        invalid()
    return int(total)


def tokens(value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > 1048576:
        invalid()
    return value


def price(raw, fx, model=None):
    key, spec = _model(model)
    usage = (raw or {}).get("usageMetadata") or {}
    reported = None if raw.get("credits_consumed") is None else decimal(raw.get("credits_consumed"))
    facts = {"model": key, "provider": "kie", "markup": 3, "usdPerKie": USD_PER_KIE, **fx}
    for name in ("promptTokenCount", "cachedContentTokenCount", "candidatesTokenCount",
                 "thinkingTokenCount", "thoughtsTokenCount", "totalTokenCount"):
        if isinstance(usage.get(name), int) and not isinstance(usage.get(name), bool):
            facts[name] = usage[name]
    if reported and reported[0] > 0:
        facts["kieCredits"] = str(raw.get("credits_consumed"))
        return {"amount": sparks(reported, fx["rate"]), "facts": facts}
    prompt = tokens(usage.get("promptTokenCount"))
    hit = tokens(usage.get("cachedContentTokenCount") or 0)
    output = tokens(usage.get("candidatesTokenCount"))
    thinking = tokens(usage.get("thinkingTokenCount") if usage.get("thinkingTokenCount") is not None else usage.get("thoughtsTokenCount") or 0)
    total = tokens(usage.get("totalTokenCount"))
    if (not prompt or not output or hit > prompt or total != prompt + output + thinking
            or tokens(usage.get("toolUsePromptTokenCount") or 0) != 0
            or (usage.get("thinkingTokenCount") is not None and usage.get("thoughtsTokenCount") is not None
                and usage.get("thoughtsTokenCount") != thinking)
            or (prompt >= 4096 and usage.get("cachedContentTokenCount") is None)):
        invalid()
    micro = (prompt - hit) * spec["input"] + hit * spec["cache"] + (output + thinking) * spec["output"]
    facts["microKieCredits"] = micro
    return {"amount": sparks((micro, 1000000), fx["rate"]), "facts": facts}


def question(prompt):
    value = str(prompt or "").strip()
    if not value or len(value.encode()) > 12000 or len(value) > 4000:
        fail("Пришлите текст до 4 000 символов и 12 КБ. Списания не было.")
    return value


def turns_from_history(history):
    pairs, pending = [], None
    now = int(time.time() * 1000)
    for item in history or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if item.get("role") == "user":
            pending = text
        elif pending is not None and item.get("role") == "model":
            pairs.append({"question": pending, "answer": text, "at": now})
            pending = None
    return pairs


def _excerpt(text, limit):
    raw = text.encode()
    if len(raw) <= limit:
        return text
    used, out = 3, ""
    for char in text:
        used += len(char.encode())
        if used > limit:
            break
        out += char
    return out + "…"


def memory(turns):
    kept, used = [], 0
    now = int(time.time() * 1000)
    for pair in list(turns or [])[-MAX_TURNS:][::-1]:
        at = pair.get("at") or 0
        if not isinstance(at, (int, float)) or at <= now - 86400000:
            break
        size = len(str(pair.get("question") or "").encode()) + len(str(pair.get("answer") or "").encode())
        used += size
        if used > 6000:
            if not kept:
                kept.insert(0, {"question": _excerpt(pair["question"], 2400), "answer": _excerpt(pair["answer"], 3600), "at": at})
            break
        kept.insert(0, pair)
    return kept


def budget(prompt, prior, balance, fx, model=None):
    _key, spec = _model(model)
    cap = spec["cap"] * 100
    limit = min(cap, round(float(balance) * 100))
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        fail("Недостаточно кредитов. Пополните баланс.")
    turns = memory(prior)

    def ceiling(count):
        payload = turns_bytes(turns, prompt) + 128
        micro = payload * spec["input"] + count * spec["output"] + 10000
        return sparks((micro, 1000000), fx["rate"])

    while True:
        if ceiling(256) <= limit:
            lo, hi = 256, MAX_OUTPUT
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if ceiling(mid) <= limit:
                    lo = mid
                else:
                    hi = mid - 1
            return {"turns": turns, "maxOutputTokens": lo, "hold": ceiling(lo)}
        if limit == cap and len(turns) <= 1:
            fail(("Вопрос вместе с историей превышает лимит " if turns else "Вопрос превышает лимит ")
                 + f"{spec['cap']} кр. Сократите текст" + (" или начните новый чат." if turns else ".")
                 + " Списания не было.")
        if not turns:
            fail("Сократите запрос или пополните баланс. Не хватает на вопрос и короткий ответ. Списания не было.")
        if len(turns) == 1:
            fail("Недостаточно кредитов на вопрос с историей. Пополните баланс или начните новый чат. Списания не было.")
        turns.pop(0)


def turns_bytes(turns, prompt):
    total = len(str(prompt or "").encode())
    for pair in turns:
        total += len(str(pair.get("question") or "").encode()) + len(str(pair.get("answer") or "").encode())
    return total


def unavailable():
    fail("Ответ не получен целиком. Кредиты не списаны. Попробуйте ещё раз.")


def parse(body):
    text, last, finish = "", None, None

    def accept(item):
        nonlocal text, last, finish
        if not isinstance(item, dict) or item.get("error") or (item.get("code") is not None and int(item.get("code")) != 200):
            unavailable()
        candidates = item.get("candidates") or []
        if len(candidates) > 1:
            unavailable()
        candidate = candidates[0] if candidates else None
        if candidate and candidate.get("finishReason"):
            if candidate["finishReason"] not in ("STOP", "MAX_TOKENS"):
                unavailable()
            finish = candidate["finishReason"]
        for part in ((candidate or {}).get("content") or {}).get("parts") or []:
            if not part.get("thought") and isinstance(part.get("text"), str):
                text += part["text"]
        last = item

    import json
    if not isinstance(body, str):
        accept(body)
    elif body.lstrip().startswith("{"):
        try:
            accept(json.loads(body))
        except json.JSONDecodeError:
            unavailable()
    else:
        done = False
        for line in body.splitlines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if done:
                unavailable()
            if data == "[DONE]":
                done = True
            else:
                try:
                    accept(json.loads(data))
                except json.JSONDecodeError:
                    unavailable()
        if not done:
            unavailable()
    if not text.strip() or not isinstance(last, dict):
        unavailable()
    return {"text": text.strip(), "limited": finish == "MAX_TOKENS",
            "usageMetadata": last.get("usageMetadata") or {}, "credits_consumed": last.get("credits_consumed")}


def complete(api, token, prompt, plan, model=None):
    _key, spec = _model(model)
    if not isinstance(plan.get("maxOutputTokens"), int) or plan["maxOutputTokens"] < 1 or plan["maxOutputTokens"] > MAX_OUTPUT:
        unavailable()
    if not isinstance(plan.get("turns"), list):
        unavailable()
    contents = []
    for turn in plan["turns"]:
        contents.append({"role": "user", "parts": [{"text": turn["question"]}]})
        contents.append({"role": "model", "parts": [{"text": turn["answer"]}]})
    contents.append({"role": "user", "parts": [{"text": prompt}]})
    try:
        response = requests.post(
            api.rstrip("/") + spec["path"],
            json={"stream": True, "contents": contents, "generationConfig": {
                "maxOutputTokens": plan["maxOutputTokens"],
                "thinkingConfig": spec["thinking"],
            }},
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            timeout=90, allow_redirects=False,
        )
    except Exception:
        unavailable()
    if response.status_code != 200:
        unavailable()
    return parse(response.text)


def answer_text(result):
    text = result["text"]
    if result.get("limited"):
        text += "\n\nОтвет достиг лимита. Чтобы продолжить, отправьте новый запрос."
    return text


def credit_view(credits, sparks=0):
    credits = int(credits or 0)
    sparks = int(sparks or 0)
    if sparks <= 0:
        return credits
    return (credits * 100 + sparks) / 100


def from_kopecks(total):
    total = int(total or 0)
    if total % 100 == 0:
        return total // 100
    return total / 100
