"""Модели GigaChat для сайта. Сеть здесь не вызывается."""

import kie_site

MODELS = (
    {"id": "giga-lite", "api": "GigaChat-2", "name": "GigaChat 2 Lite",
     "desc": "Короткий ответ. Без фото. Лимит в день", "credits": 0, "limit": 30},
    {"id": "giga-pro", "api": "GigaChat-2-Pro", "name": "GigaChat 2 Pro",
     "desc": "Текст без фото. Лимит в день", "credits": 4, "limit": 10},
    {"id": "giga-max", "api": "GigaChat-2-Max", "name": "GigaChat 2 Max",
     "desc": "Сильнее Pro. Без фото. Лимит в день", "credits": 10, "limit": 5},
    {"id": "giga-ultra", "api": "GigaChat-3-Ultra", "name": "GigaChat 3 Ultra",
     "desc": "Самый сильный GigaChat. Без фото. Лимит в день", "credits": 15, "limit": 5},
)


def by_id(slug):
    return next((dict(item) for item in MODELS if item["id"] == slug), None)


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def sanitize(raw):
    known = {item["id"] for item in MODELS}
    out = {}
    for key, item in (raw or {}).items():
        if key not in known or not isinstance(item, dict):
            continue
        saved = {}
        if "cost" in item and item["cost"] != "":
            cost = _number(item["cost"])
            if cost is not None:
                saved["cost"] = max(0, int(round(cost)))
        if "limit" in item:
            if item["limit"] is None or item["limit"] == "":
                saved["limit"] = None
            else:
                limit = _number(item["limit"])
                if limit is not None:
                    saved["limit"] = max(0, int(round(limit)))
        out[key] = saved
    return out


def apply_saved(spec, saved):
    out = dict(spec)
    saved = saved or {}
    if "cost" in saved:
        out["credits"] = saved["cost"]
    if "limit" in saved:
        out["limit"] = saved["limit"]
    return out


def public_row(spec):
    return {"id": spec["id"], "kind": "text", "name": spec["name"], "desc": spec["desc"],
            "credits": spec["credits"], "photo": "forbidden", "min_price": spec["credits"]}


def messages(prompt, history, limit=3500):
    return kie_site.chat_turns(prompt, history, limit)
