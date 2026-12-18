"""Картинки Братухи, которых не было в меню сайта.

Поля и варианты взяты из JSON Schema Public API. Запрос начинается с примера
документации, выбор пользователя подставляется поверх него. Чужие поля не
добавляются, пустые файлы из примера не отправляются. Цена сайта — цена
Братухи, умноженная на 3 и округлённая вверх до кредита.
"""
import copy
import json
import math
from pathlib import Path

import requests

MARKUP = 3
_FILE = Path(__file__).with_name("bratukha_image_catalog.json")
CATALOG = json.loads(_FILE.read_text(encoding="utf-8"))
_FILE_WORDS = ("image", "url", "mask", "file", "cref", "sref", "dref", "palette", "reference")
_PROMPT_NAMES = {"prompt", "brief", "instruction"}
_ASPECT_NAMES = {"aspect_ratio", "aspectratio", "size", "image_size", "image_size_image", "image_size_svg", "edit_aspect_ratio"}


class ChoiceError(ValueError):
    pass


def credits(rub):
    if isinstance(rub, bool) or not isinstance(rub, (int, float)) or rub <= 0 or rub > 10**6:
        raise ChoiceError("Братуха не назвала цену этой картинки")
    return max(1, math.ceil(float(rub) * MARKUP - 1e-9))


def _is_file(name, spec):
    if spec.get("enum") is not None or name in _PROMPT_NAMES or "prompt" in name:
        return False
    low = name.lower()
    if spec.get("type") == "array":
        return any(word in low for word in _FILE_WORDS)
    return spec.get("type") == "string" and any(word in low for word in _FILE_WORDS)


def _walk(properties, required, path, out):
    for name, spec in (properties or {}).items():
        if not isinstance(spec, dict):
            continue
        here = path + [name]
        kind = spec.get("type")
        if kind == "object":
            _walk(spec.get("properties"), spec.get("required") or [], here, out)
            continue
        node = {
            "key": ".".join(here), "path": here, "name": name, "title": spec.get("title") or name,
            "required": name in (required or []), "type": kind, "enum": list(spec.get("enum") or []),
            "min": spec.get("minimum"), "max": spec.get("maximum"), "preset": spec.get("default"),
            "max_len": spec.get("maxLength"), "max_items": spec.get("maxItems") or 1,
        }
        if _is_file(name, spec):
            node["kind"] = "images"
        elif name in _PROMPT_NAMES and kind == "string":
            node["kind"] = "prompt"
        elif kind == "string" and spec.get("enum") is not None:
            node["kind"] = "enum"
        elif kind == "boolean":
            node["kind"] = "bool"
        elif kind in ("number", "integer"):
            node["kind"] = "number"
        elif kind == "string":
            node["kind"] = "text"
        else:
            continue
        out.append(node)


def _nodes(slug):
    spec = CATALOG[slug]
    found = []
    _walk(spec.get("properties"), spec.get("required"), [], found)
    return found


def _main_prompt(nodes):
    prompts = [node for node in nodes if node["kind"] == "prompt"]
    named = [node for node in prompts if node["name"] == "prompt"]
    pool = named or prompts
    return sorted(pool, key=lambda node: (len(node["path"]), node["key"]))[0] if pool else None


def _get(obj, path):
    cur = obj
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set(obj, path, value):
    cur = obj
    for part in path[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[path[-1]] = value


def _drop(obj, path):
    cur = obj
    for part in path[:-1]:
        if not isinstance(cur, dict):
            return
        cur = cur.get(part)
    if isinstance(cur, dict):
        cur.pop(path[-1], None)


def _default(node, example):
    current = _get(example, node["path"])
    if node["kind"] == "enum":
        if current in node["enum"]:
            return current
        if node.get("preset") in node["enum"]:
            return node["preset"]
        return node["enum"][0] if node["enum"] else None
    if node["kind"] == "bool":
        return current if isinstance(current, bool) else False
    if node["kind"] == "number":
        if isinstance(current, (int, float)) and not isinstance(current, bool):
            return current
        if isinstance(node.get("preset"), (int, float)) and not isinstance(node.get("preset"), bool):
            return node["preset"]
        return node["min"] if node["min"] is not None else 0
    if isinstance(current, str):
        return current
    return ""


def _controls(slug):
    example = CATALOG[slug].get("example") or {}
    main = _main_prompt(_nodes(slug))
    rows = []
    for node in _nodes(slug):
        if node["kind"] in ("images", "prompt") or (main and node["key"] == main["key"]):
            continue
        if node["kind"] == "text" and node["name"] in ("negative_prompt", "extra_prompt", "layer_prompt", "niche", "target_audience", "extra"):
            pass
        elif node["kind"] not in ("enum", "bool", "number", "text"):
            continue
        if node["kind"] == "text" and node["name"] not in ("negative_prompt", "extra_prompt", "layer_prompt", "niche", "target_audience", "extra", "task_id", "custom_id"):
            continue
        row = {"key": node["key"], "title": node["title"], "type": node["kind"], "default": _default(node, example)}
        if node["enum"]:
            values = node["enum"]
            if slug == "midjourney" and node["key"] == "generation_type":
                values = [item for item in values if item not in ("upscale", "remix")]
            row["values"] = values
        if node["min"] is not None:
            row["min"] = node["min"]
        if node["max"] is not None:
            row["max"] = node["max"]
        if node["max_len"]:
            row["max_len"] = node["max_len"]
        rows.append(row)
    return rows


def _aspects(slug):
    values = []
    for node in _nodes(slug):
        if node["kind"] != "enum" or node["name"].lower() not in _ASPECT_NAMES:
            continue
        for item in node["enum"]:
            if item not in values and (item == "auto" or (isinstance(item, str) and ":" in item and item.replace(":", "").replace(".", "").isdigit())):
                values.append(item)
    return values


def _image_slots(slug):
    return [node for node in _nodes(slug) if node["kind"] == "images"]


def _max_images(slug):
    slots = _image_slots(slug)
    if not slots:
        return 0
    return sum(int(node.get("max_items") or 1) for node in slots)


def video_models():
    models = {}
    for slug, spec in CATALOG.items():
        slots = _image_slots(slug)
        aspects = _aspects(slug)
        prompt = _main_prompt(_nodes(slug))
        photo = "forbidden"
        if slots:
            photo = "required" if any(node["required"] for node in slots) else None
        models[slug] = {
            "kind": "image", "tool": slug, "name": spec["name"], "full": True,
            "desc": spec.get("description") or spec["name"],
            "credits": credits(spec["from"]) if spec.get("from") else 1, "from_price": True,
            "photo": photo, "aspects": aspects, "no_aspect": not aspects,
            "controls": _controls(slug), "max_images": _max_images(slug),
            "prompt_max": int((prompt or {}).get("max_len") or 20000),
        }
    return models


def _coerce(node, raw):
    if node["kind"] == "enum":
        value = raw if raw in node["enum"] else None
        if value is None:
            raise ChoiceError(f"Для «{node['title']}» нет варианта {raw}")
        return value
    if node["kind"] == "bool":
        if isinstance(raw, bool):
            return raw
        if str(raw).lower() in ("1", "true", "yes", "on", "да"):
            return True
        if str(raw).lower() in ("0", "false", "no", "off", "нет"):
            return False
        raise ChoiceError(f"Для «{node['title']}» нужно да или нет")
    if node["kind"] == "number":
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ChoiceError(f"Для «{node['title']}» нужно число")
        if node["min"] is not None and value < node["min"]:
            raise ChoiceError(f"«{node['title']}» меньше {node['min']}")
        if node["max"] is not None and value > node["max"]:
            raise ChoiceError(f"«{node['title']}» больше {node['max']}")
        return int(value) if float(value).is_integer() else value
    text = str(raw or "")
    if node.get("max_len"):
        text = text[:node["max_len"]]
    return text


def _mode_name(body):
    value = body.get("generation_type")
    if not isinstance(value, str):
        value = body.get("generation_mode")
    return value if isinstance(value, str) else ""


def _preferred_file(node, body):
    name = node["name"]
    mode = _mode_name(body)
    if mode == "mask" or body.get("use_mask") is True:
        return name == "mask_url"
    if mode in ("edit", "edits"):
        return name in ("image", "image_url")
    if mode == "image":
        return name == "image_url"
    if mode == "layer_decomposition":
        return name == "layer_image_url"
    if body.get("use_sref") is True and name == "sref":
        return True
    if body.get("use_dref") is True and name == "dref":
        return True
    if body.get("use_cref") is True and name == "cref":
        return True
    return False


def _pair_options(slug, body, chosen):
    """Опция из документации иногда работает только вместе с другим полем. Меняем его, если пользователь сам его не задал."""
    if slug == "gpt-image-2-6" and body.get("output_format") == "gif" and "mode" not in chosen:
        body["mode"] = "cheap"
    if slug == "krea-3" and "mode" not in chosen and (body.get("resolution") == "4k" or body.get("aspect_ratio") == "auto"):
        body["mode"] = "cheap"
    version = (body.get("mj") or {}).get("version") if isinstance(body.get("mj"), dict) else None
    if slug == "midjourney" and body.get("speed") == "turbo" and "mj.version" not in chosen and version in ("8.1", "8.2", "niji 8"):
        body["mj"]["version"] = "9"


def build(slug, prompt, urls, options=None, aspect=None):
    if slug not in CATALOG:
        raise ChoiceError("Эта модель выключена")
    nodes = _nodes(slug)
    by_key = {node["key"]: node for node in nodes}
    example = CATALOG[slug].get("example") or {}
    body = copy.deepcopy(example) if isinstance(example, dict) else {}
    for node in nodes:
        if node["kind"] == "images":
            _drop(body, node["path"])
    chosen = options if isinstance(options, dict) else {}
    for key, raw in chosen.items():
        node = by_key.get(str(key))
        if not node or node["kind"] in ("images", "prompt"):
            continue
        _set(body, node["path"], _coerce(node, raw))
    for node in nodes:
        if node["kind"] in ("images", "prompt") or not node["required"]:
            continue
        if _get(body, node["path"]) is None:
            _set(body, node["path"], _default(node, example))
    active = body.get("generation_type") if isinstance(body.get("generation_type"), str) else None
    main = _main_prompt(nodes)
    text = str(prompt or "").strip()
    if main:
        limit = int(main.get("max_len") or 20000)
        text = text[:limit]
        if len(text) < 1:
            raise ChoiceError("Опишите, какую картинку сделать")
        for node in nodes:
            if node["kind"] != "prompt" or node["name"] not in _PROMPT_NAMES:
                continue
            if active and len(node["path"]) > 1 and node["path"][0] != active:
                continue
            _set(body, node["path"], text)
    if active:
        for name in ("imagine", "edits", "blend", "upscale", "remix"):
            if name != active:
                body.pop(name, None)
    _pair_options(slug, body, chosen)
    if aspect:
        for node in nodes:
            if node["kind"] == "enum" and node["name"].lower() in _ASPECT_NAMES and aspect in node["enum"]:
                if str(node["key"]) not in chosen:
                    _set(body, node["path"], aspect)
    remaining = [url for url in (urls or []) if isinstance(url, str) and url]
    slots = []
    for node in _image_slots(slug):
        if active and node["path"] and node["path"][0] not in (active,) and len(node["path"]) > 1 and not _preferred_file(node, body):
            continue
        slots.append(node)
    slots.sort(key=lambda node: (not _preferred_file(node, body), not node["required"], -(node.get("max_items") or 1)))
    for node in slots:
        if not remaining:
            continue
        if node["type"] == "array":
            take = remaining[:int(node.get("max_items") or 1)]
            remaining = remaining[len(take):]
            _set(body, node["path"], take)
        else:
            _set(body, node["path"], remaining.pop(0))
    return body


def estimate(api, token, slug, payload):
    try:
        response = requests.post(
            str(api).rstrip("/") + "/operations/estimate",
            json={"tool": slug, "input": payload},
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            timeout=30, allow_redirects=False,
        )
    except Exception as exc:
        raise ChoiceError("Братуха не ответила, цена не рассчитана") from exc
    try:
        data = response.json()
    except Exception:
        data = {}
    if response.status_code != 200:
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        raise ChoiceError(err.get("message") or "Братуха не приняла такие настройки")
    return data.get("cost")
