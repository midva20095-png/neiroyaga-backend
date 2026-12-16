"""Shared login and reset limits stored in PostgreSQL, with a wide network bucket."""
import ipaddress

SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_attempts (
    id BIGSERIAL PRIMARY KEY,
    scope TEXT NOT NULL,
    subject TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS auth_attempts_lookup ON auth_attempts (scope, subject, created_at DESC);
"""

LIMITS = {
    "login-email": (8, "15 minutes"),
    "login-net": (80, "15 minutes"),
    "reset-email": (5, "1 day"),
    "reset-net": (30, "1 hour"),
    "signup-email": (5, "1 day"),
    "signup-net": (30, "1 hour"),
}


def client_ip(source) -> str:
    """Client address for a public Railway request.

    Railway's HTTP edge overwrites X-Real-IP with the connecting client.
    https://docs.railway.com/networking/public-networking/specs-and-limits
    A comma-separated value uses the rightmost entry. Without X-Real-IP the
    rightmost X-Forwarded-For entry is only a fallback for local tests.
    """
    if hasattr(source, "headers"):
        real = str(source.headers.get("x-real-ip") or "").strip()
        header = real or str(source.headers.get("x-forwarded-for") or "")
    else:
        header = str(source or "")
    raw = header.split(",")[-1].strip()
    if "%" in raw:
        raw = raw.split("%", 1)[0]
    try:
        return ipaddress.ip_address(raw).compressed
    except ValueError:
        return ""


def client_network(source) -> str:
    """Wide bucket of the Railway client address, so one NAT is not a single user."""
    raw = client_ip(source)
    if not raw and not hasattr(source, "headers"):
        raw = str(source or "").split(",")[-1].strip()
    if "%" in raw:
        raw = raw.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return "net:unparsed"
    if isinstance(ip, ipaddress.IPv4Address):
        network = ipaddress.ip_network(f"{ip}/24", strict=False)
    else:
        network = ipaddress.ip_network(f"{ip}/64", strict=False)
    return "net:" + network.network_address.compressed


async def too_many(con, scope: str, subject: str) -> bool:
    limit, window = LIMITS[scope]
    count = await con.fetchval(
        f"SELECT COUNT(*) FROM auth_attempts WHERE scope=$1 AND subject=$2 AND created_at > now() - interval '{window}'",
        scope, subject)
    return int(count or 0) >= limit


async def record(con, scope: str, subject: str):
    await con.execute("INSERT INTO auth_attempts(scope, subject) VALUES($1,$2)", scope, subject)


async def clear_subject(con, scope: str, subject: str):
    await con.execute("DELETE FROM auth_attempts WHERE scope=$1 AND subject=$2", scope, subject)


async def purge_expired(con):
    await con.execute("DELETE FROM auth_attempts WHERE created_at < now() - interval '2 days'")
