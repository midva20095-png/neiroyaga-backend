"""Persistent session revocation registry for the existing PostgreSQL backend.

Positive revocations may be cached locally; an absent fingerprint must be
checked against PostgreSQL before granting access. This prevents a stale
negative cache from accepting a revoked token after deployment overlap.
"""
import asyncio
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS site_revoked_sessions (
    fingerprint TEXT PRIMARY KEY CHECK (length(fingerprint) = 64),
    expires_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS site_revoked_sessions_expiry_idx
    ON site_revoked_sessions (expires_at);
"""
UPSERT = """
INSERT INTO site_revoked_sessions (fingerprint, expires_at) VALUES ($1, $2)
ON CONFLICT (fingerprint) DO UPDATE SET expires_at =
    GREATEST(site_revoked_sessions.expires_at, EXCLUDED.expires_at)
"""
LOAD = "SELECT fingerprint, expires_at FROM site_revoked_sessions WHERE expires_at > $1"
CLEAN = "DELETE FROM site_revoked_sessions WHERE expires_at <= $1"
LOOKUP = "SELECT expires_at FROM site_revoked_sessions WHERE fingerprint=$1 AND expires_at > $2"


class RevocationRegistry:
    def __init__(self, pool, clock=time.time):
        self._pool = pool
        self._clock = clock
        self._revoked = {}
        self._lock = asyncio.Lock()
        self.ready = False

    def _now(self):
        return int(self._clock())

    def is_revoked(self, claims):
        """Fail closed before the initial persistent load; don't query per request."""
        if not self.ready or claims is None:
            return True
        return self._revoked.get(claims.fingerprint, 0) > self._now()

    async def is_revoked_authoritative(self, claims):
        """Never cache a negative result. DB errors propagate; caller denies access."""
        if not self.ready or claims is None or claims.expires <= self._now():
            return True
        if self.is_revoked(claims):
            return True
        async with self._pool.acquire() as con:
            exp = await con.fetchval(LOOKUP, claims.fingerprint, self._now())
        if exp is not None:
            self._revoked[claims.fingerprint] = max(
                int(exp), self._revoked.get(claims.fingerprint, 0))
            return True
        # A concurrent revoke in this process may have completed during the lookup.
        return claims.expires <= self._now() or self.is_revoked(claims)

    async def revoked_active(self, sessions):
        """Batch-check active session claims; no query for an empty connection set."""
        now = self._now()
        invalid = set()
        pending = set()
        for claims in sessions:
            key = claims.fingerprint
            if claims.expires <= now or self.is_revoked(claims):
                invalid.add(key)
            else:
                pending.add(key)
        if not pending:
            return invalid
        keys = list(pending)
        async with self._pool.acquire() as con:
            for i in range(0, len(keys), 256):
                rows = await con.fetch(
                    "SELECT fingerprint, expires_at FROM site_revoked_sessions "
                    "WHERE fingerprint = ANY($1::text[]) AND expires_at > $2",
                    keys[i:i+256], now)
                for row in rows:
                    invalid.add(row["fingerprint"])
                    key, exp = row["fingerprint"], int(row["expires_at"])
                    self._revoked[key] = max(exp, self._revoked.get(key, 0))
        invalid.update(c.fingerprint for c in sessions
                       if c.expires <= self._now() or self.is_revoked(c))
        return invalid

    async def initialize(self):
        async with self._lock:
            async with self._pool.acquire() as con:
                await con.execute(SCHEMA)
                rows = await con.fetch(LOAD, self._now())
            self._merge(rows)
            self.ready = True

    def _merge(self, rows):
        now = self._now()
        self._revoked = {key: exp for key, exp in self._revoked.items() if exp > now}
        for row in rows:
            key, exp = row["fingerprint"], int(row["expires_at"])
            if exp > now:
                self._revoked[key] = max(exp, self._revoked.get(key, 0))

    async def refresh(self):
        """Merge durable records; remove only expired revocations."""
        async with self._lock:
            async with self._pool.acquire() as con:
                rows = await con.fetch(LOAD, self._now())
                await con.execute(CLEAN, self._now())
            self._merge(rows)

    async def revoke(self, claims):
        """Persist before acknowledging logout; callers verify claims first."""
        if not self.ready:
            raise RuntimeError("Session revocation store is not ready")
        if claims is None:
            raise ValueError("Verified claims required")
        async with self._lock:
            if claims.expires <= self._now():
                return
            async with self._pool.acquire() as con:
                await con.execute(UPSERT, claims.fingerprint, claims.expires)
            self._revoked[claims.fingerprint] = max(
                claims.expires, self._revoked.get(claims.fingerprint, 0))
