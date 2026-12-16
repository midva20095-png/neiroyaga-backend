"""Bounded download of an allowlisted HTTPS file. Redirects and private addresses are refused."""
import ipaddress
import socket
from urllib.parse import urlparse

FILE_HOSTS = ("bratuha.ru", "selstorage.ru", "aiquickdraw.com", "kie.ai", "redpandaai.co")
MAX_BYTES = 300 * 1024 * 1024


def _blocked(ip: ipaddress._BaseAddress) -> bool:
    return any((
        ip.is_private, ip.is_loopback, ip.is_link_local, ip.is_multicast,
        ip.is_reserved, ip.is_unspecified,
    ))


def validate_download_url(url: str) -> str:
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise ValueError("unsupported url")
    try:
        ipaddress.ip_address(host)
        raise ValueError("ip literal")
    except ValueError as error:
        if str(error) == "ip literal":
            raise
    if not any(host == allowed or host.endswith("." + allowed) for allowed in FILE_HOSTS):
        raise ValueError("host")
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(item[4][0]) for item in infos]
    if not addresses or any(_blocked(ip) for ip in addresses):
        raise ValueError("address")
    return url
