"""Оплата текстовых моделей Братухи, которых нет среди моделей сайта.

Цены — рубли за 1 млн токенов со страницы чата bratuha.ru. Сумма умножается на 3
и округляется вверх до искры: 1 искра = 0,01 кредита = 1 копейка.
Кэш отдельной ценой на странице не указан, поэтому весь вход считается по цене входа.
Рассуждения, которые уже входят в выходные токены, второй раз не прибавляются.
"""
import neon_text

MAX_OUTPUT = neon_text.MAX_OUTPUT


def _sparks_raw(units):
    if not isinstance(units, int) or isinstance(units, bool) or units < 0 or units > 10**15:
        neon_text.invalid()
    return (units * 300 + 1_000_000 - 1) // 1_000_000


def _cap(inp, out):
    sparks_n = _sparks_raw((12000 + 128) * inp + MAX_OUTPUT * out)
    return max(5, (sparks_n + 99) // 100)


# Страница чата bratuha.ru и страница GPT: фото читают только эти модели.
# Документы чат отдаёт всем моделям текстом. Qwen3.8 Max фото не читает.
_VISION = {"gemini-3.8-flash", "gpt-5.6-terra", "gpt-6-luna", "qwen3.5-9b", "seed-2.0-mini"}


def _spec(name, inp, out, images=False):
    cap = _cap(inp, out)
    return {"name": name, "desc": f"Оплата по факту, от 0,01 кр. {neon_text._offer(images, True)}",
            "input": inp, "output": out, "cap": cap, "family": "chat",
            "images": images, "docs": True, "native_pdf": False,
            "image_mimes": {"image/jpeg", "image/png", "image/webp"} if images else set()}


def _fill():
    rows = (
        ("claude-fable-5.2", "Claude Fable 5.2", 1000, 5000),
        ("claude-fable-5.1", "Claude Fable 5.1", 1200, 6000),
        ("gemini-4-carbon", "Gemini 4 Carbon", 320, 1600),
        ("gemini-4-argon", "Gemini 4 Argon", 320, 1600),
        ("gemini-3.8-flash", "Gemini 3.8 Flash", 90, 450),
        ("gpt-5.6-terra", "GPT 5.6 Terra", 240, 1480),
        ("qwen3.8-max", "Qwen3.8 Max", 200, 600),
        ("gemini-3.1-flash-lite-preview", "Gemini 3.1 Flash Lite", 50, 250),
        ("gpt-6-luna", "GPT 6 Luna", 15, 60),
        ("claude-haiku-5-5", "Claude Haiku 5.5", 16, 80),
        ("minimax-m3.1-flash", "MiniMax M3.1 Flash", 35, 120),
        ("qwen3.5-9b", "Qwen3.5 9B", 10, 30),
        ("seed-2.0-mini", "Seed 2.0 Mini", 20, 80),
    )
    return {key: _spec(name, inp, out, images=key in _VISION) for key, name, inp, out in rows}


MODELS = _fill()


def _model(model):
    spec = MODELS.get(model)
    if not spec:
        neon_text.fail("Эта модель выключена. Кредиты не списаны.")
    return model, spec


def public_row(key):
    name, spec = _model(key)
    return {"id": name, "kind": "text", "name": spec["name"], "desc": spec["desc"],
            "credits": spec["cap"], "photo": "optional" if spec.get("images") else "forbidden",
            "files": True, "min_price": 0.01, "metered": True}


def prepare_files(raw_files, model=None):
    _key, spec = _model(model)
    return neon_text.prepare_files(raw_files, spec=spec)


def question(prompt):
    return neon_text.question(prompt)


def budget(prompt, prior, balance, fx, model=None, extra=0):
    _key, spec = _model(model)
    cap = spec["cap"] * 100
    limit = min(cap, round(float(balance) * 100))
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        neon_text.fail("Недостаточно кредитов. Пополните баланс.")
    if not isinstance(extra, int) or isinstance(extra, bool) or extra < 0:
        neon_text.invalid()
    turns = neon_text.memory(prior)

    def ceiling(count):
        payload = neon_text.turns_bytes(turns, prompt) + 128 + extra
        return _sparks_raw(payload * spec["input"] + count * spec["output"])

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
            neon_text.fail(("Вопрос вместе с историей превышает лимит " if turns else "Вопрос превышает лимит ")
                           + f"{spec['cap']} кр. Сократите текст" + (" или начните новый чат." if turns else ".")
                           + " Списания не было.")
        if not turns:
            neon_text.fail("Сократите запрос или пополните баланс. Не хватает на вопрос и короткий ответ. Списания не было.")
        if len(turns) == 1:
            neon_text.fail("Недостаточно кредитов на вопрос с историей. Пополните баланс или начните новый чат. Списания не было.")
        turns.pop(0)


def price(raw, fx, model=None):
    key, spec = _model(model)
    usage = (raw or {}).get("usage") or {}
    prompt = neon_text.tokens(usage.get("prompt_tokens"))
    output = neon_text.tokens(usage.get("completion_tokens"))
    total = usage.get("total_tokens")
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    if (not prompt or not output or not isinstance(reasoning, int) or isinstance(reasoning, bool)
            or reasoning < 0 or reasoning > output
            or (total is not None and neon_text.tokens(total) != prompt + output)):
        neon_text.invalid()
    facts = {"model": key, "provider": "bratukha", "markup": 3, "currency": "RUB",
             "inputRubPer1M": spec["input"], "outputRubPer1M": spec["output"],
             "prompt_tokens": prompt, "completion_tokens": output}
    if isinstance(fx, dict) and fx.get("day"):
        facts["day"] = fx["day"]
    amount = _sparks_raw(prompt * spec["input"] + output * spec["output"])
    if amount <= 0:
        neon_text.invalid()
    return {"amount": amount, "facts": facts}


def _request_body(key, prompt, plan, files=None):
    messages = []
    for turn in plan["turns"]:
        messages.append({"role": "user", "content": turn["question"]})
        messages.append({"role": "assistant", "content": turn["answer"]})
    messages.append({"role": "user", "content": neon_text.chat_content(prompt, files)})
    return {"model": key, "stream": True, "stream_options": {"include_usage": True},
            "messages": messages, "max_tokens": plan["maxOutputTokens"]}


def complete(api, token, prompt, plan, model=None, files=None):
    key, _spec = _model(model)
    if not isinstance(plan.get("maxOutputTokens"), int) or plan["maxOutputTokens"] < 1 or plan["maxOutputTokens"] > MAX_OUTPUT:
        neon_text.unavailable()
    if not isinstance(plan.get("turns"), list):
        neon_text.unavailable()
    body = _request_body(key, prompt, plan, files)
    try:
        response = neon_text.requests.post(
            api.rstrip("/") + "/chat/completions",
            json=body,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            timeout=90, allow_redirects=False,
        )
    except Exception:
        neon_text.unavailable()
    if response.status_code != 200:
        neon_text.unavailable()
    return neon_text.parse(response.text, "chat")
