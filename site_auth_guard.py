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


def client_network(source) -> str:
    """Last X-Forwarded-For hop, then a /24 or /64 bucket. Railway appends the connecting client."""
    if hasattr(source, "headers"):
        header = source.headers.get("x-forwarded-for", "")
    else:
        header = source
    raw = str(header or "").split(",")[-1].strip()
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
