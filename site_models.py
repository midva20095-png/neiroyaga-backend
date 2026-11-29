import json


def parse_off(raw):
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    off = data.get("off")
    if not isinstance(off, list):
        return set()
    return {str(item) for item in off if str(item).strip()}


def dump_off(ids):
    return json.dumps({"off": sorted({str(item) for item in ids if str(item).strip()})}, ensure_ascii=False)


def sanitize_prices(raw, known):
    allowed = {str(item) for item in known or []}
    out = {}
    for key, value in (raw or {}).items():
        if str(key) not in allowed or value == "":
            continue
        try:
            number = int(round(float(value)))
        except (TypeError, ValueError):
            continue
        out[str(key)] = max(0, number)
    return out


def price_factor(default, saved):
    if saved is None:
        return 1
    base = int(default or 0)
    if base <= 0:
        return 1
    return saved / base


def scaled_amount(amount, factor):
    return max(0, int(round(float(amount or 0) * factor)))


def visible(rows, off, bratukha, kie, giga=True):
    blocked = set(off or [])
    out = []
    for row in rows:
        if row["id"] in blocked:
            continue
        source = row.get("source")
        if source == "kie" and not kie:
            continue
        if source == "bratukha" and not bratukha:
            continue
        if source == "giga" and not giga:
            continue
        out.append(row)
    return out
