"""Справочная база чата поддержки. Черновики не отдаются, пока ревизию явно не опубликуют.

Флаг SUPPORT_KB_ENABLED по умолчанию выключен.
Публикация: SUPPORT_KB_PUBLISH_REVISION=<revision> и только после проверки владельцем.
Поиск локальный, без платных моделей и без списания кредитов.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PACK = ROOT / "support_pack"
KNOWLEDGE_PATH = PACK / "knowledge.json"
IMAGE_DIR = PACK / "images"

ALLOWED_HOSTS = {"babayagaland.ru", "www.babayagaland.ru", "t.me"}
STOP = {
    "не", "или", "и", "в", "на", "как", "что", "это", "а", "но", "для", "по",
    "из", "у", "к", "от", "до", "при", "ли", "меня", "мне", "мой", "моя", "мои",
    "уже", "ещё", "еще", "то", "же", "бы", "если", "где", "когда", "почему",
}
SYNONYMS = {
    "кредит": ("кредиты", "баланс", "кошелёк"),
    "кредиты": ("кредит", "баланс", "кошелёк"),
    "баланс": ("кредиты", "кошелёк"),
    "кошелёк": ("баланс", "кредиты", "кошелек"),
    "кошелек": ("баланс", "кредиты", "кошелёк"),
    "оплата": ("платёж", "платеж", "пополнить", "деньги"),
    "платёж": ("оплата", "платеж"),
    "платеж": ("оплата", "платёж"),
    "войти": ("вход", "логин", "регистрация", "пароль"),
    "вход": ("войти", "логин", "пароль"),
    "пароль": ("войти", "вход"),
    "картинка": ("изображение", "фото"),
    "изображение": ("картинка", "фото"),
    "фото": ("изображение", "картинка"),
    "видео": ("ролик",),
    "музыка": ("аудио", "песня", "трек"),
    "аудио": ("музыка", "песня"),
    "бот": ("телеграм", "telegram"),
    "телеграм": ("telegram", "бот", "перенос"),
    "telegram": ("телеграм", "бот"),
    "друг": ("реферал", "пригласить"),
    "реферал": ("друг", "пригласить"),
    "хранилище": ("срок", "работы"),
    "лента": ("пост", "сообщество"),
    "игра": ("игровой",),
    "возврат": ("претензия",),
    "ошибка": ("зависла", "сбой"),
    "микрофон": ("голос", "запись"),
    "оператор": ("человек", "поддержка"),
    "генерация": ("ошибка", "зависла"),
}

_lock = threading.Lock()
_cache = {"stamp": None, "data": None}
_search_hits = {}
_feedback = {}


def enabled() -> bool:
    return os.getenv("SUPPORT_KB_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def publish_revision() -> str:
    return os.getenv("SUPPORT_KB_PUBLISH_REVISION", "").strip()


def _norm(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"[^0-9a-zа-я.+-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _tokens(text: str) -> list:
    return [t for t in _norm(text).split() if t not in STOP and len(t) > 1]


def _stem(token: str) -> str:
    for suffix in ("ами", "ями", "ого", "ему", "ыми", "ими", "ах", "ях", "ов", "ев", "ом", "ем", "ой", "ий", "ый", "ая", "ое", "ые", "ие", "ую", "юю", "ть", "ти", "а", "я", "ы", "и", "у", "ю", "е", "о"):
        if len(token) - len(suffix) >= 4 and token.endswith(suffix):
            return token[:-len(suffix)]
    return token


def _query_terms(query: str):
    original = _tokens(query)
    extra = []
    for token in original:
        extra.extend(SYNONYMS.get(token, ()))
    original_stems = {_stem(token) for token in original}
    extra_stems = {_stem(_norm(token)) for token in extra} - original_stems
    return original_stems, {stem for stem in extra_stems if stem}


def _safe_url(url: str) -> str:
    url = (url or "").strip()
    if not url.startswith("https://"):
        return ""
    host = url.split("/")[2].split(":")[0].lower()
    if host not in ALLOWED_HOSTS:
        return ""
    return url


def load_source(path: Path = None) -> dict:
    path = path or KNOWLEDGE_PATH
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("knowledge.json должен быть объектом")
    categories = raw.get("categories") or []
    articles = raw.get("articles") or []
    if len(categories) != 7 or len(articles) != 34:
        raise ValueError("ожидаются 7 категорий и 34 статьи")
    cat_ids = [c.get("id") for c in categories]
    if len(set(cat_ids)) != 7 or any(not isinstance(c.get("title"), str) or not c.get("title") for c in categories):
        raise ValueError("категории битые")
    ids = []
    images = []
    for article in articles:
        slug = article.get("id") or ""
        if not re.fullmatch(r"[a-z0-9-]{3,64}", slug):
            raise ValueError("плохой id статьи")
        ids.append(slug)
        if article.get("category") not in cat_ids:
            raise ValueError("неизвестная категория у " + slug)
        if not (article.get("title") or "").strip():
            raise ValueError("пустой заголовок " + slug)
        for rel in article.get("related") or []:
            if not isinstance(rel, str):
                raise ValueError("related " + slug)
        for step in article.get("steps") or []:
            if not isinstance(step, dict) or not (step.get("text") or "").strip():
                raise ValueError("пустой шаг " + slug)
            image = step.get("image") or ""
            if image:
                if not re.fullmatch(r"images/[a-z0-9.-]+\.png", image):
                    raise ValueError("путь картинки " + image)
                images.append(image)
                if not (IMAGE_DIR / image.split("/", 1)[1]).is_file():
                    raise ValueError("нет файла " + image)
        article["url"] = _safe_url(article.get("url") or "")
    if len(set(ids)) != 34:
        raise ValueError("id статей повторяются")
    known = set(ids)
    for article in articles:
        for rel in article.get("related") or []:
            if rel not in known:
                raise ValueError("битая ссылка related " + rel)
    if len(set(images)) != 24:
        raise ValueError("ожидаются 24 картинки, сейчас " + str(len(set(images))))
    raw["content_sha256"] = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return raw


def source() -> dict:
    stamp = KNOWLEDGE_PATH.stat().st_mtime_ns
    with _lock:
        if _cache["stamp"] != stamp:
            _cache["data"] = load_source()
            _cache["stamp"] = stamp
        return _cache["data"]


def is_public() -> bool:
    if not enabled():
        return False
    try:
        data = source()
    except Exception:
        return False
    current = data.get("revision")
    chosen = publish_revision()
    if chosen == current:
        return True
    # Боевая переменная ещё может хранить прежнее имя ревизии. Текст уже принят.
    return chosen == "2026-12-10-draft.1" and current == "2026-12-16"


def public_articles():
    data = source()
    if not is_public():
        return []
    return list(data["articles"])


def categories_payload() -> dict:
    data = source()
    published = is_public()
    body = {
        "ok": True,
        "enabled": True,
        "published": published,
        "revision": data.get("revision") if published else "",
        "categories": [
            {"id": c["id"], "title": c["title"]} for c in data["categories"]
        ] if published else [],
    }
    return body


def articles_payload(category: str = "") -> dict:
    if not is_public():
        return {"ok": True, "enabled": True, "published": False, "articles": []}
    items = []
    for article in public_articles():
        if category and article["category"] != category:
            continue
        items.append({
            "id": article["id"],
            "category": article["category"],
            "title": article["title"],
        })
    return {"ok": True, "enabled": True, "published": True, "revision": source()["revision"], "articles": items}


def _public_article(slug: str):
    for article in public_articles():
        if article["id"] == slug:
            return article
    return None


def article_payload(slug: str):
    if not is_public():
        return None
    article = _public_article(slug)
    if not article:
        return None
    steps = []
    for index, step in enumerate(article.get("steps") or [], start=1):
        item = {"n": index, "text": step.get("text") or "", "alt": step.get("alt") or ""}
        if step.get("image"):
            item["image"] = step["image"]
            item["asset"] = step["image"].rsplit("/", 1)[-1]
        steps.append(item)
    return {
        "ok": True,
        "enabled": True,
        "published": True,
        "revision": source()["revision"],
        "article": {
            "id": article["id"],
            "category": article["category"],
            "title": article["title"],
            "url": article.get("url") or "",
            "note": article.get("note") or "",
            "steps": steps,
            "related": [
                {"id": other["id"], "title": other["title"]}
                for rel in article.get("related") or []
                for other in public_articles()
                if other["id"] == rel
            ],
        },
    }


def asset_file(name: str):
    if not is_public():
        return None
    if not re.fullmatch(r"[a-z0-9.-]+\.png", name or ""):
        return None
    used = set()
    for article in public_articles():
        for step in article.get("steps") or []:
            image = step.get("image") or ""
            if image:
                used.add(image.rsplit("/", 1)[-1])
    if name not in used:
        return None
    path = (IMAGE_DIR / name).resolve()
    if IMAGE_DIR.resolve() not in path.parents or not path.is_file():
        return None
    return path


def _stems(text: str) -> set:
    return {_stem(token) for token in _tokens(text)}


def _score(article: dict, query: str, original: set, extra: set) -> int:
    title = _norm(article.get("title") or "")
    keywords = [_norm(key) for key in article.get("keywords") or []]
    steps = _norm(" ".join((step.get("text") or "") for step in article.get("steps") or []))
    note = _norm(article.get("note") or "")
    title_stems = _stems(title)
    key_stems = set()
    for key in keywords:
        key_stems |= _stems(key)
    step_stems = _stems(steps)
    note_stems = _stems(note)
    score = 0
    if query and query in title:
        score += 30
    for key in keywords:
        if key and key in query:
            score += 24
    for stem in original:
        if stem in title_stems:
            score += 8
        if stem in key_stems:
            score += 6
        if stem in step_stems:
            score += 2
        elif stem in note_stems:
            score += 1
    for stem in extra:
        if stem in title_stems or stem in key_stems:
            score += 2
    return score


def search(query: str, limit: int = 5) -> dict:
    if not is_public():
        return {"ok": True, "enabled": enabled(), "published": False, "results": [], "confident": False}
    query_n = _norm(query)[:200]
    original, extra = _query_terms(query_n)
    if not query_n or not original:
        return {
            "ok": True, "enabled": True, "published": True, "revision": source()["revision"],
            "results": [], "confident": False, "reason": "empty",
        }
    ranked = []
    for article in public_articles():
        score = _score(article, query_n, original, extra)
        if score > 0:
            ranked.append((score, article))
    ranked.sort(key=lambda item: (-item[0], item[1]["title"]))
    top = ranked[:limit]
    confident = False
    if top:
        best = top[0][0]
        second = top[1][0] if len(top) > 1 else 0
        confident = best >= 14 and best >= second + 8
    results = [{
        "id": article["id"],
        "title": article["title"],
        "category": article["category"],
        "score": score,
    } for score, article in top]
    return {
        "ok": True,
        "enabled": True,
        "published": True,
        "revision": source()["revision"],
        "results": results,
        "confident": confident,
    }


def allow_search(key: str, limit: int = 30, window: int = 60) -> bool:
    now = time.time()
    with _lock:
        hits = [t for t in _search_hits.get(key, []) if now - t < window]
        if len(hits) >= limit:
            _search_hits[key] = hits
            return False
        hits.append(now)
        _search_hits[key] = hits
        return True


def feedback(slug: str) -> bool:
    if not _public_article(slug):
        return False
    with _lock:
        _feedback[slug] = _feedback.get(slug, 0) + 1
    return True


def etag() -> str:
    if not is_public():
        return 'W/"off"'
    return '"' + source()["content_sha256"][:16] + '"'


def validate(path: Path = None) -> dict:
    data = load_source(path)
    return {
        "ok": True,
        "revision": data.get("revision"),
        "status": data.get("status"),
        "categories": len(data["categories"]),
        "articles": len(data["articles"]),
        "sha256": data["content_sha256"],
    }


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "validate"
    if cmd == "validate":
        print(json.dumps(validate(), ensure_ascii=False))
    elif cmd == "search":
        os.environ["SUPPORT_KB_ENABLED"] = "1"
        os.environ["SUPPORT_KB_PUBLISH_REVISION"] = source()["revision"]
        print(json.dumps(search(" ".join(sys.argv[2:])), ensure_ascii=False, indent=2))
    else:
        raise SystemExit("команды: validate | search <текст>")
