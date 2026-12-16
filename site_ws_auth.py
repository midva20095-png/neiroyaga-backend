"""Strict first-frame authentication for the website AI chat."""
import re
import site_session

ORIGINS = frozenset({
    "https://babayagaland.ru",
    "https://www.babayagaland.ru",
    "https://neiroyaga-website-production.up.railway.app",
})
PREFIX = "SYSTEM_CHAT_AUTH:"
CABINET_PREFIX = "SYSTEM_CABINET_AUTH:"
TOKEN = re.compile(r"[A-Za-z0-9_-]+={0,2}\Z")


def allowed_origin(origin):
    return isinstance(origin, str) and origin in ORIGINS


def frame_token(frame, *, prefix=PREFIX):
    if not isinstance(frame, str) or len(frame) > 4096 or not frame.startswith(prefix):
        return ""
    token = frame[len(prefix):]
    if not TOKEN.fullmatch(token):
        return ""
    return token


def frame_subject(frame, secret, now=None, *, prefix=PREFIX):
    return site_session.subject(frame_token(frame, prefix=prefix), secret, now)
