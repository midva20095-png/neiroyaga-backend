"""Bounded download of an allowlisted HTTPS file.

The TCP connection goes to the address that was just checked. A later DNS
answer cannot move the same request onto a private or metadata address.
Redirects are refused.
"""
import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlparse

FILE_HOSTS = ("bratuha.ru", "selstorage.ru", "aiquickdraw.com", "kie.ai", "redpandaai.co")
MAX_BYTES = 300 * 1024 * 1024


def _blocked(ip: ipaddress._BaseAddress) -> bool:
    return any((
        ip.is_private, ip.is_loopback, ip.is_link_local, ip.is_multicast,
        ip.is_reserved, ip.is_unspecified,
    ))


def _host_and_target(url: str):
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
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    return host, target


def _public_addresses(host: str):
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = []
    for item in infos:
        ip = ipaddress.ip_address(item[4][0])
        if ip not in addresses:
            addresses.append(ip)
    if not addresses or any(_blocked(ip) for ip in addresses):
        raise ValueError("address")
    return addresses


def validate_download_url(url: str) -> str:
    host, _target = _host_and_target(url)
    _public_addresses(host)
    return url


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, ip: ipaddress._BaseAddress, timeout: float):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        raw = socket.create_connection((self._ip.compressed, self.port), timeout=self.timeout)
        try:
            peer = ipaddress.ip_address(raw.getpeername()[0])
            if peer != self._ip or _blocked(peer):
                raise OSError("peer mismatch")
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def pinned_get(url: str, timeout: float = 30):
    """Open one GET to the validated address. The caller closes the connection."""
    host, target = _host_and_target(url)
    ip = _public_addresses(host)[0]
    connection = PinnedHTTPSConnection(host, ip, timeout)
    connection.request("GET", target, headers={
        "Host": host,
        "Accept": "*/*",
        "User-Agent": "NeyroyagaFile/1",
        "Connection": "close",
    })
    response = connection.getresponse()
    return connection, response
