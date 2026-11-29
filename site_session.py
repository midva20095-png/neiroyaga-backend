import base64
import hashlib
import hmac
import time


def subject(token, secret, now=None) -> str:
    """Почта из действующего пропуска. Пусто, если пропуска нет или подпись не сходится."""
    if not token or not secret:
        return ""
    now = time.time() if now is None else now
    try:
        raw = base64.urlsafe_b64decode(str(token).encode()).decode()
        email, exp, sig = raw.rsplit("|", 2)
        expected = hmac.new(str(secret).encode(), f"{email}|{exp}".encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, expected) and int(exp) > now:
            return str(email or "").strip().lower()
    except Exception:
        return ""
    return ""


def _authorized(email, token, secret, require, now) -> bool:
    if not require:
        return True
    return subject(token, secret, now) == str(email or "").strip().lower() and bool(str(email or "").strip())


def pick_user(header, body_email, body_token, query_email, query_token, secret, require, now=None):
    """Почта и пропуск. Если в теле почты нет, она берётся из действующего пропуска."""
    now = time.time() if now is None else now
    tokens = []
    for item in (header or "", body_token or "", query_token or ""):
        item = str(item).strip()
        if item.lower().startswith("bearer "):
            item = item[7:].strip()
        if item and item not in tokens:
            tokens.append(item)
    email = str(body_email or query_email or "").strip().lower()
    if not email:
        for token in tokens:
            found = subject(token, secret, now)
            if found:
                return found, token
        return "", tokens[0] if tokens else ""
    for token in tokens:
        if _authorized(email, token, secret, require, now):
            return email, token
    return email, tokens[0] if tokens else ""
