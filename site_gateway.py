"""Доверенный адрес клиента, который передаёт шлюз сайта."""
import hmac
import ipaddress
import os


def _valid_ip(value: str) -> str:
    text = str(value or "").strip()
    if text.startswith("[") and "]" in text:
        text = text[1:text.index("]")]
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


def client_ip(headers) -> str:
    """Возвращает IP только при совпадении секрета шлюза. Иначе пустая строка."""
    secret = os.getenv("SITE_GATEWAY_KEY") or ""
    if len(secret) < 32:
        return ""
    given = str(headers.get("x-ny-gateway-key") or "")
    if len(given) != len(secret) or not hmac.compare_digest(given, secret):
        return ""
    return _valid_ip(headers.get("x-ny-client-ip") or "")
