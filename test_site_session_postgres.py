"""Railway predeploy: real PostgreSQL, temporary table only, no account data."""
import asyncio
import os
import time
from contextlib import asynccontextmanager

import asyncpg
import site_session
from site_session_revocation import RevocationRegistry


class ConnectionPool:
    def __init__(self, con):
        self.con = con

    @asynccontextmanager
    async def acquire(self):
        yield self.con


async def main():
    con = await asyncpg.connect(os.environ["DATABASE_URL"], timeout=10, command_timeout=10)
    try:
        # Explicit temporary relation shadows any existing permanent relation.
        # The transaction is rolled back even on success.
        async with con.transaction():
            await con.execute("CREATE TEMP TABLE site_revoked_sessions "
                              "(fingerprint TEXT PRIMARY KEY CHECK(length(fingerprint)=64), expires_at BIGINT NOT NULL) "
                              "ON COMMIT DROP")
            await con.execute("SET LOCAL search_path TO pg_temp")
            pool = ConnectionPool(con)
            registry = RevocationRegistry(pool)
            other = RevocationRegistry(pool)
            await registry.initialize()
            await other.initialize()
            secret = "synthetic-test-only"
            a = site_session.claims(site_session.issue("fixture@example.invalid", secret, 600), secret)
            b = site_session.claims(site_session.issue("fixture@example.invalid", secret, 600), secret)
            assert not await registry.is_revoked_authoritative(a)
            await other.revoke(a)
            assert await registry.is_revoked_authoritative(a)
            assert not await registry.is_revoked_authoritative(b)
            assert await registry.revoked_active([a,b]) == {a.fingerprint}
            fresh = RevocationRegistry(pool)
            await fresh.initialize()
            assert fresh.is_revoked(a)
            start = time.monotonic()
            for _ in range(50):
                assert not await fresh.is_revoked_authoritative(b)
            elapsed = time.monotonic() - start
            print(f"SESSION SQL ACCEPTANCE PASS 50 lookups {elapsed*1000:.1f} ms total; temporary table only")
            # No persistent changes: temp table drops on transaction completion.
    finally:
        await con.close()


if __name__ == "__main__":
    asyncio.run(main())
