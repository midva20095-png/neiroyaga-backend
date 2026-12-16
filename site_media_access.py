"""Private object access. Grants are not session tokens and are checked against revocation."""
import base64
import hashlib
import hmac
import re
import time

PUBLIC_PREFIXES = ("templates/", "profiles/", "forum/", "stories/", "albums/")
PRIVATE_PREFIXES = ("works/", "chat/")
_GRANT = re.compile(r"[A-Za-z0-9_-]{20,}")


def classify(key: str) -> str:
    key = str(key or "")
    if "|" in key or key.startswith(PUBLIC_PREFIXES):
        return "public" if "|" not in key and key.startswith(PUBLIC_PREFIXES) else "deny"
    if key.startswith(PRIVATE_PREFIXES):
        return "private"
    return "deny"


def issue_access(key, claims, secret, ttl=3600, now=None) -> str:
    now = int(time.time() if now is None else now)
    exp = min(int(claims.expires), now + int(ttl))
    if classify(key) != "private" or exp <= now or not secret:
        raise ValueError("invalid media grant")
    email = str(claims.email or "").strip().lower()
    if not email or "|" in email:
        raise ValueError("invalid media grant")
    payload = f"{key}|{exp}|{claims.fingerprint}|{int(claims.generation)}|{email}"
    sig = hmac.new(str(secret).encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode().rstrip("=")


def read_access(token, key, secret, now=None):
    """Return (fingerprint, generation) when the grant matches this object and is unexpired."""
    now = time.time() if now is None else now
    if classify(key) != "private" or not isinstance(token, str) or not _GRANT.fullmatch(token) or not secret:
        return None
    try:
        pad = "=" * (-len(token) % 4)
        raw = base64.b64decode(token + pad, altchars=b"-_", validate=True).decode()
        key_part, exp, fingerprint, generation, email, sig = raw.split("|")
        payload = raw.rsplit("|", 1)[0]
        expected = hmac.new(str(secret).encode(), payload.encode(), hashlib.sha256).hexdigest()
        if (not hmac.compare_digest(sig, expected) or key_part != key or int(exp) <= now
                or not re.fullmatch(r"[0-9a-f]{64}", fingerprint) or not re.fullmatch(r"[0-9]{1,10}", generation)
                or "@" not in email):
            return None
        return fingerprint, int(generation), email.strip().lower()
    except (ValueError, UnicodeError):
        return None


async def object_is_published(con, key: str) -> bool:
    """A private key may be fetched without a grant only when a public surface already shows it."""
    if key.startswith("works/"):
        found = await con.fetchval(
            """SELECT 1 FROM forum_posts fp
               WHERE NOT fp.hidden AND (fp.skey=$1 OR EXISTS (
                   SELECT 1 FROM works w WHERE w.skey=$1 AND w.id=fp.work_id))
               LIMIT 1""", key)
        return bool(found)
    if key.startswith("chat/"):
        found = await con.fetchval(
            "SELECT 1 FROM hall_messages WHERE file_key=$1 AND NOT hidden LIMIT 1", key)
        return bool(found)
    return False
