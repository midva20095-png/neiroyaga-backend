"""Opt-in PostgreSQL restore rehearsal. Uses synthetic accounts and a TEMP table only."""
import asyncio
import hashlib
import hmac
import json
import os
import unittest

import asyncpg
from site_account_backup import encode_row, encrypt, decrypt


def synthetic_hash(password, salt):
    iterations = 200_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()
    return "pbkdf2$%s$%s$%s" % (iterations, salt, digest)


class RestoreRehearsal(unittest.IsolatedAsyncioTestCase):
    async def test_round_trip_on_postgresql(self):
        # No queries on the production users table. No persistent DDL or DML.
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            self.skipTest("DATABASE_URL unavailable for rehearsal")
        try:
            con = await asyncpg.connect(dsn, timeout=8, command_timeout=8)
        except Exception:
            self.fail("PostgreSQL connection unavailable for rehearsal")
        accounts = [
            {"email": "zero@example.invalid", "credits": 0,
             "password_hash": synthetic_hash("fixture-zero", "a"*32)},
            {"email": "credit@example.invalid", "credits": 12345,
             "password_hash": synthetic_hash("fixture-credit", "b"*32)},
        ]
        key = os.urandom(32)
        payload = b'{"format":"neiroyaga-accounts-v1","users":[' + b",".join(map(encode_row, accounts)) + b"]}"
        restored = json.loads(decrypt(encrypt(payload, key), key))["users"]
        tx = con.transaction()
        try:
            await tx.start()
            try:
                await con.execute("""
                    CREATE TEMP TABLE ny_restore_rehearsal (
                        email TEXT PRIMARY KEY,
                        password_hash TEXT NOT NULL,
                        credits INTEGER NOT NULL CHECK (credits >= 0)
                    ) ON COMMIT DROP
                """)
                await con.executemany(
                    "INSERT INTO pg_temp.ny_restore_rehearsal(email,credits,password_hash) VALUES($1,$2,$3)",
                    [(r["email"],r["credits"],r["password_hash"]) for r in restored])
                actual = [dict(r) for r in await con.fetch(
                    "SELECT email,credits,password_hash FROM pg_temp.ny_restore_rehearsal ORDER BY email")]
                self.assertEqual(actual, sorted(accounts, key=lambda r:r["email"]))
                for row in actual:
                    password = "fixture-zero" if row["email"].startswith("zero") else "fixture-credit"
                    _, rounds, salt, digest = row["password_hash"].split("$")
                    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(rounds)).hex()
                    self.assertTrue(hmac.compare_digest(digest, candidate))
                async with con.transaction():
                    with self.assertRaises(asyncpg.UniqueViolationError):
                        async with con.transaction():
                            await con.execute("INSERT INTO pg_temp.ny_restore_rehearsal VALUES($1,$2,$3)",
                                              accounts[0]["email"], accounts[0]["password_hash"], 1)
                async with con.transaction():
                    with self.assertRaises(asyncpg.CheckViolationError):
                        async with con.transaction():
                            await con.execute("INSERT INTO pg_temp.ny_restore_rehearsal VALUES($1,$2,$3)",
                                              "negative@example.invalid", accounts[0]["password_hash"], -1)
            finally:
                await tx.rollback()
            self.assertIsNone(await con.fetchval("SELECT to_regclass('pg_temp.ny_restore_rehearsal')::text"))
        finally:
            await con.close()


if __name__ == "__main__":
    unittest.main()
