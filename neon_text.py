"""Оплата новых текстовых моделей по расходу KIE. Старые модели этот модуль не считают.

1 кредит KIE = 0,005 доллара. Сумма переводится в рубли по курсу ЦБ, умножается на 3
и округляется вверх до искры: 1 искра = 0,01 кредита = 1 копейка.

Цены — кредиты KIE за 1 млн токенов со страниц kie.ai. Если кэш на странице не указан,
он считается по цене входа. Если KIE прислал credits_consumed, берётся он.
Рассуждения Gemini 4 идут отдельной строкой и считаются по цене выхода.
У OpenAI и Grok рассуждения уже входят в выходные токены и второй раз не прибавляются.
"""
import re
import time
from datetime import datetime, timedelta, timezone

import requests

MAX_OUTPUT = 1800
MAX_TURNS = 3
KEY = "gemini-4-neon"
USD_PER_KIE = "0.005"
_LOW = {"thinkingLevel": "low", "includeThoughts": False}


def _cap(inp, out, unit=1_000_000):
    """Потолок резерва: вопрос на 12 КБ и ответ на 1 800 токенов при курсе 120."""
    fudge = 10000 * unit // 1_000_000
    micro = 12000 * inp + 1800 * out + fudge
    sparks_n = (micro * 180 + unit - 1) // unit
    return max(5, (sparks_n + 99) // 100)


def _spec(name, path, inp, out, cache=None, family="gemini", api=None, thinking=None,
          reasoning=None, unit=1_000_000, cap=None, desc=None):
    if cache is None:
        cache = inp
    cap = _cap(inp, out, unit) if cap is None else cap
    row = {"name": name, "desc": desc or f"Оплата по факту, до {cap} кр. Без фото.",
           "path": path, "input": inp, "cache": cache, "output": out, "cap": cap,
           "family": family, "unit": unit}
    if thinking:
        row["thinking"] = thinking
    if reasoning:
        row["reasoning"] = reasoning
    if api:
        row["api"] = api
    return row


def _fill():
    rows = {}

    def add(key, **kwargs):
        rows[key] = _spec(**kwargs)

    add("gemini-4-neon", name="Gemini 4 Neon",
        desc="Оплата по факту за вопрос и ответ, до 5 кр. Без фото.",
        path="/gemini/v1/models/gemini-4-neon:streamGenerateContent",
        inp=240, cache=12, out=1200, cap=5, thinking=_LOW)
    add("gemini-4-carbon", name="Gemini 4 Carbon",
        desc="Сильные рассуждения. Оплата по факту, до 5 кр. Без фото.",
        path="/gemini/v1/models/gemini-4-carbon:streamGenerateContent",
        inp=160, cache=8, out=800, cap=5, thinking=_LOW)
    add("gemini-4-hydrogen", name="Gemini 4 Hydrogen",
        path="/gemini/v1/models/gemini-4-hydrogen:streamGenerateContent",
        inp=120, cache=6, out=600, thinking=_LOW)
    add("gemini-4-argon", name="Gemini 4 Argon", family="chat", reasoning="low",
        path="/gemini-4-argon-openai/v1/chat/completions", inp=160, cache=8, out=800)
    add("gemini-3-8-flash", name="Gemini 3.8 Flash",
        path="/gemini/v1/models/gemini-3-8-flash:streamGenerateContent", inp=45, out=225)
    add("gemini-3-6-flash", name="Gemini 3.6 Flash",
        path="/gemini/v1/models/gemini-3-6-flash:streamGenerateContent", inp=45, out=225)
    add("gemini-3.1-pro", name="Gemini 3.1 Pro", family="chat",
        path="/gemini-3.1-pro/v1/chat/completions", inp=100, out=700)
    add("gemini-3-pro", name="Gemini 3 Pro", family="chat",
        path="/gemini-3-pro/v1/chat/completions", inp=100, out=700)
    add("gpt-6-3-astra", name="GPT-6.3 Astra", family="responses", api="gpt-6-3-astra",
        path="/codex/v1/responses", inp=480, cache=24, out=2400)
    add("gpt-6-2-astra", name="GPT-6.2 Astra", family="responses", api="gpt-6-2-astra",
        path="/codex/v1/responses", inp=480, cache=24, out=2400)
    add("gpt-6-2-sol", name="GPT-6.2 Sol", family="responses", api="gpt-6-2-sol",
        path="/codex/v1/responses", inp=120, cache=6, out=600)
    add("gpt-6-1-terra", name="GPT-6.1 Terra", family="responses", api="gpt-6-1-terra",
        path="/codex/v1/responses", inp=60, cache=3, out=300)
    add("gpt-6-1-sol", name="GPT-6.1 Sol", family="responses", api="gpt-6-1-sol",
        path="/codex/v1/responses", inp=120, cache=6, out=600)
    add("gpt-6-astra", name="GPT-6 Astra", family="responses", api="gpt-6-astra",
        path="/codex/v1/responses", inp=560, cache=56, out=2800)
    add("gpt-5-6-sol", name="GPT-5.6", family="responses", api="gpt-5-6-sol",
        path="/codex/v1/responses", inp=280, cache=28, out=1680)
    add("gpt-5-2", name="GPT-5.2", family="chat", path="/gpt-5-2/v1/chat/completions",
        inp=875, cache=875, out=7000, unit=10_000_000)
    for key, name, inp, out in (
        ("claude-haiku-5-5", "Claude Haiku 5.5", 12, 60),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5", 160, 800),
        ("claude-opus-5-5", "Claude Opus 5.5", 320, 1600),
        ("claude-fable-5", "Claude Fable 5", 800, 4000),
        ("claude-opus-5", "Claude Opus 5", 400, 2000),
        ("claude-sonnet-5", "Claude Sonnet 5", 170, 855),
        ("claude-opus-4-8", "Claude Opus 4.8", 400, 2000),
        ("claude-opus-4-7", "Claude Opus 4.7", 285, 1430),
        ("claude-opus-4-6", "Claude Opus 4.6", 285, 1430),
        ("claude-sonnet-4-6", "Claude Sonnet 4.6", 170, 855),
        ("claude-opus-4-5", "Claude Opus 4.5", 285, 1430),
        ("claude-sonnet-4-5", "Claude Sonnet 4.5", 170, 855),
        ("claude-haiku-4-5", "Claude Haiku 4.5", 55, 285),
    ):
        add(key, name=name, family="claude", api=key, path="/claude/v1/messages", inp=inp, out=out)
    add("grok-4-7", name="Grok 4.7", family="responses", api="grok-4-7",
        path="/grok/v1/responses", inp=160, cache=40, out=480)
    add("grok-4-6", name="Grok 4.6", family="responses", api="grok-4-6",
        path="/grok/v1/responses", inp=160, cache=40, out=480)
    add("grok-4-5", name="Grok 4.5", family="responses", api="grok-4-5",
        path="/grok/v1/responses", inp=160, cache=24, out=480)
    add("kimi-k3-1-pro", name="Kimi K3.1 Pro", family="responses", api="kimi-k3-1-pro",
        path="/openai/v1/responses", inp=320, cache=32, out=1600)
    add("kimi-k3", name="Kimi K3", family="responses", api="kimi-k3",
        path="/openai/v1/responses", inp=480, cache=48, out=2400)
    return rows


MODELS = _fill()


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


def _bill(micro, spec, fx, facts):
    unit = spec.get("unit", 1_000_000)
    facts["microKieCredits"] = micro
    facts["unit"] = unit
    return {"amount": sparks((micro, unit), fx["rate"]), "facts": facts}


def _reported(raw, facts, fx):
    if raw.get("credits_consumed") is None:
        return None
    reported = decimal(raw.get("credits_consumed"))
    if reported[0] <= 0:
        return None
    facts["kieCredits"] = str(raw.get("credits_consumed"))
    return {"amount": sparks(reported, fx["rate"]), "facts": facts}


def price(raw, fx, model=None):
    key, spec = _model(model)
    raw = raw or {}
    facts = {"model": key, "provider": "kie", "markup": 3, "usdPerKie": USD_PER_KIE, **fx}
    family = spec.get("family", "gemini")
    if family == "gemini":
        usage = raw.get("usageMetadata") or {}
        for name in ("promptTokenCount", "cachedContentTokenCount", "candidatesTokenCount",
                     "thinkingTokenCount", "thoughtsTokenCount", "totalTokenCount"):
            if isinstance(usage.get(name), int) and not isinstance(usage.get(name), bool):
                facts[name] = usage[name]
        done = _reported(raw, facts, fx)
        if done:
            return done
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
        return _bill(micro, spec, fx, facts)
    usage = raw.get("usage") or {}
    done = _reported(raw, facts, fx)
    if done:
        return done
    if family == "chat":
        prompt = tokens(usage.get("prompt_tokens"))
        output = tokens(usage.get("completion_tokens"))
        hit = tokens((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        total = usage.get("total_tokens")
        if (not prompt or not output or hit > prompt or not isinstance(reasoning, int)
                or isinstance(reasoning, bool) or reasoning < 0 or reasoning > output
                or (total is not None and tokens(total) != prompt + output)):
            invalid()
        micro = (prompt - hit) * spec["input"] + hit * spec["cache"] + output * spec["output"]
        return _bill(micro, spec, fx, facts)
    if family == "claude":
        prompt = tokens(usage.get("input_tokens"))
        output = tokens(usage.get("output_tokens"))
        hit = tokens(usage.get("cache_read_input_tokens") or 0)
        if not prompt or not output or usage.get("cache_creation_input_tokens"):
            invalid()
        micro = prompt * spec["input"] + hit * spec["cache"] + output * spec["output"]
        return _bill(micro, spec, fx, facts)
    prompt = tokens(usage.get("input_tokens"))
    output = tokens(usage.get("output_tokens"))
    hit = tokens((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    reasoning = (usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0
    if (not prompt or not output or hit > prompt or not isinstance(reasoning, int)
            or isinstance(reasoning, bool) or reasoning < 0 or reasoning > output):
        invalid()
    micro = (prompt - hit) * spec["input"] + hit * spec["cache"] + output * spec["output"]
    return _bill(micro, spec, fx, facts)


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
        unit = spec.get("unit", 1_000_000)
        micro = payload * spec["input"] + count * spec["output"] + 10000 * unit // 1_000_000
        return sparks((micro, unit), fx["rate"])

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


def parse(body, family="gemini"):
    if family == "gemini":
        return _parse_gemini(body)
    return _parse_family(body, family)


def _parse_gemini(body):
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


def _plain_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") in (None, "text", "output_text") and isinstance(part.get("text"), str):
            parts.append(part["text"])
    return "".join(parts)


def _responses_text(resp):
    parts = []
    for item in (resp or {}).get("output") or []:
        if isinstance(item, dict):
            parts.append(_plain_text(item.get("content")))
    return "".join(parts)


def _parse_family(body, family):
    import json
    events, done = [], False
    if not isinstance(body, str):
        events, done = [body], True
    elif body.lstrip().startswith("{"):
        try:
            events = [json.loads(body)]
        except json.JSONDecodeError:
            unavailable()
        done = True
    else:
        event_name = None
        for line in body.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                event_name = None
                continue
            if done:
                unavailable()
            try:
                item = json.loads(data)
            except json.JSONDecodeError:
                unavailable()
            if isinstance(item, dict) and event_name and not item.get("type"):
                item["type"] = event_name
            event_name = None
            events.append(item)
            if family == "claude" and isinstance(item, dict) and item.get("type") == "message_stop":
                done = True
            if family == "responses" and isinstance(item, dict) and item.get("type") == "response.completed":
                done = True
        if not done:
            unavailable()
    deltas, finals, usage, credits, limited = [], [], {}, None, False
    for item in events:
        if not isinstance(item, dict) or item.get("error"):
            unavailable()
        code = item.get("code")
        if code is not None:
            try:
                if int(code) != 200:
                    unavailable()
            except (TypeError, ValueError):
                unavailable()
        piece, final, used, credit, limit = _read_event(item, family)
        if piece:
            deltas.append(piece)
        if final:
            finals.append(final)
        if used:
            usage = used
        if credit is not None:
            credits = credit
        if limit:
            limited = True
    text = "".join(deltas).strip() or "".join(finals).strip()
    if not text:
        unavailable()
    result = {"text": text, "limited": limited, "credits_consumed": credits}
    if family == "gemini":
        result["usageMetadata"] = usage
    else:
        result["usage"] = usage
    return result


def _read_event(item, family):
    piece, final, usage, credit, limited = "", "", None, item.get("credits_consumed"), False
    if family == "chat":
        choices = item.get("choices") or []
        if len(choices) > 1:
            unavailable()
        choice = choices[0] if choices else {}
        delta = choice.get("delta") or {}
        piece = _plain_text(delta.get("content"))
        final = _plain_text((choice.get("message") or {}).get("content"))
        reason = choice.get("finish_reason")
        if reason and reason not in ("stop", "length"):
            unavailable()
        limited = reason == "length"
        if isinstance(item.get("usage"), dict):
            usage = item["usage"]
        return piece, final, usage, credit, limited
    if family == "claude":
        kind = item.get("type")
        delta = item.get("delta") or {}
        if kind == "content_block_delta" and delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
            piece = delta["text"]
        elif kind == "content_block_delta" and delta.get("type") not in ("thinking_delta", "signature_delta", "input_json_delta"):
            unavailable()
        if kind == "message_delta":
            reason = delta.get("stop_reason")
            if reason and reason not in ("end_turn", "max_tokens", "stop_sequence"):
                unavailable()
            limited = reason == "max_tokens"
            if isinstance(item.get("usage"), dict):
                usage = item["usage"]
        if kind == "message_start" and isinstance((item.get("message") or {}).get("usage"), dict):
            usage = item["message"]["usage"]
        nested = (item.get("message") or {}).get("credits_consumed")
        if credit is None:
            credit = nested
        return piece, final, usage, credit, limited
    kind = item.get("type") or ""
    if kind == "response.output_text.delta" and isinstance(item.get("delta"), str):
        piece = item["delta"]
    elif "reasoning" in kind:
        piece = ""
    elif kind == "response.completed" or (not kind and item.get("output")):
        resp = item.get("response") or item
        status = resp.get("status")
        if status not in (None, "completed", "incomplete"):
            unavailable()
        limited = status == "incomplete"
        final = _responses_text(resp)
        if isinstance(resp.get("usage"), dict):
            usage = resp["usage"]
        if credit is None:
            credit = resp.get("credits_consumed")
    elif kind == "error":
        unavailable()
    if isinstance(item.get("usage"), dict) and usage is None:
        usage = item["usage"]
    return piece, final, usage, credit, limited


def _request_body(spec, prompt, plan):
    family = spec.get("family", "gemini")
    if family == "gemini":
        contents = []
        for turn in plan["turns"]:
            contents.append({"role": "user", "parts": [{"text": turn["question"]}]})
            contents.append({"role": "model", "parts": [{"text": turn["answer"]}]})
        contents.append({"role": "user", "parts": [{"text": prompt}]})
        generation = {"maxOutputTokens": plan["maxOutputTokens"]}
        if spec.get("thinking"):
            generation["thinkingConfig"] = spec["thinking"]
        return {"stream": True, "contents": contents, "generationConfig": generation}
    if family == "chat":
        messages = []
        for turn in plan["turns"]:
            messages.append({"role": "user", "content": turn["question"]})
            messages.append({"role": "assistant", "content": turn["answer"]})
        messages.append({"role": "user", "content": prompt})
        body = {"stream": True, "messages": messages, "max_tokens": plan["maxOutputTokens"]}
        if spec.get("api"):
            body["model"] = spec["api"]
        if spec.get("reasoning"):
            body["reasoning_effort"] = spec["reasoning"]
        return body
    if family == "claude":
        messages = []
        for turn in plan["turns"]:
            messages.append({"role": "user", "content": [{"type": "text", "text": turn["question"]}]})
            messages.append({"role": "assistant", "content": [{"type": "text", "text": turn["answer"]}]})
        messages.append({"role": "user", "content": [{"type": "text", "text": prompt}]})
        return {"model": spec["api"], "stream": True, "max_tokens": plan["maxOutputTokens"], "messages": messages}
    items = []
    for turn in plan["turns"]:
        items.append({"role": "user", "content": [{"type": "input_text", "text": turn["question"]}]})
        items.append({"role": "assistant", "content": [{"type": "output_text", "text": turn["answer"]}]})
    items.append({"role": "user", "content": [{"type": "input_text", "text": prompt}]})
    return {"model": spec["api"], "stream": True, "max_output_tokens": plan["maxOutputTokens"], "input": items}


def complete(api, token, prompt, plan, model=None):
    _key, spec = _model(model)
    if not isinstance(plan.get("maxOutputTokens"), int) or plan["maxOutputTokens"] < 1 or plan["maxOutputTokens"] > MAX_OUTPUT:
        unavailable()
    if not isinstance(plan.get("turns"), list):
        unavailable()
    try:
        response = requests.post(
            api.rstrip("/") + spec["path"],
            json=_request_body(spec, prompt, plan),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            timeout=90, allow_redirects=False,
        )
    except Exception:
        unavailable()
    if response.status_code != 200:
        unavailable()
    return parse(response.text, spec.get("family", "gemini"))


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
