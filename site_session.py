import base64
import binascii
import hashlib
import hmac
import re
import secrets
import time
from typing import NamedTuple


class SessionClaims(NamedTuple):
    email: str
    expires: int
    fingerprint: str
    generation: int = 0


def issue(email, secret, ttl, now=None, generation=0):
    """Each login gets its own signed session identity, even within one second."""
    email = str(email or "").strip().lower()
    generation = int(generation)
    if not email or "|" in email or not secret or ttl <= 0 or generation < 0 or generation > 2_000_000_000:
        raise ValueError("Invalid session arguments")
    exp = int(time.time() if now is None else now) + int(ttl)
    payload = f"{email}|{exp}|{secrets.token_hex(16)}|{generation}"
    sig = hmac.new(str(secret).encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def claims(token, secret, now=None):
    """Verify legacy and unique-session tokens; fingerprint the signed payload, not its encoding."""
    if not isinstance(token, str) or not token or len(token) > 4096 or not secret:
        return None
    now = time.time() if now is None else now
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", token):
            return None
        raw = base64.b64decode(token.encode(), altchars=b"-_", validate=True).decode()
        parts = raw.split("|")
        generation = 0
        if len(parts) == 3:
            email, exp, sig = parts
        elif len(parts) == 4:
            email, exp, nonce, sig = parts
            if not re.fullmatch(r"[0-9a-f]{32}", nonce):
                return None
        elif len(parts) == 5:
            email, exp, nonce, gen, sig = parts
            if not re.fullmatch(r"[0-9a-f]{32}", nonce) or not re.fullmatch(r"[0-9]{1,10}", gen):
                return None
            generation = int(gen)
        else:
            return None
        payload = raw.rsplit("|", 1)[0]
        expected = hmac.new(str(secret).encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected) or int(exp) <= now or not email.strip():
            return None
        return SessionClaims(email.strip().lower(), int(exp), hashlib.sha256(raw.encode()).hexdigest(), generation)
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        return None


def subject(token, secret, now=None) -> str:
    """Почта из действующего подписанного пропуска (без проверки реестра отзыва)."""
    session = claims(token, secret, now)
    return session.email if session else ""


def _authorized(email, token, secret, require, now) -> bool:
    if not require:
        return True
    return subject(token, secret, now) == str(email or "").strip().lower() and bool(str(email or "").strip())


def pick_user(header, body_email, body_token, query_email, query_token, secret, require, now=None):
    """Почта и пропуск. Если в теле почты нет, она берётся из действующего пропуска."""
    now = time.time() if now is None else now
    # Query tokens are ignored. A session secret in a URL reaches logs, history and Referer.
    tokens = []
    for item in (header or "", body_token or ""):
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
