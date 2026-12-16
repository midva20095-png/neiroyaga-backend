import hashlib
import json
import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from fastapi import FastAPI
from starlette.requests import Request
import site_account_backup as b

TOKEN = 'a' * 64
KEY = 'b' * 64
ROW = {'email': 'fixture@example.invalid', 'credits': 42, 'password_hash': 'pbkdf2$200000$' + 'c'*32 + '$' + 'd'*64, 'ignored': 'never exported'}

class Pool:
    def __init__(self, rows): self.rows, self.calls = rows, 0
    @asynccontextmanager
    async def acquire(self, **kw):
        self.calls += 1
        yield self
    @asynccontextmanager
    async def transaction(self, **kw):
        assert kw == {'isolation':'repeatable_read','readonly':True}
        yield
    async def cursor(self, query, **kw):
        assert query == b.QUERY
        for row in self.rows: yield row

class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'SITE_ACCOUNT_BACKUP_ENABLED':'1','SITE_ACCOUNT_BACKUP_TOKEN':TOKEN,'SITE_ACCOUNT_BACKUP_KEY':KEY})
        self.env.start(); self.addCleanup(self.env.stop)
        self.pool = Pool([ROW])
        app = FastAPI(); b.install(app, lambda:self.pool)
        self.handler = next(r.endpoint for r in app.routes if r.path == '/api/backup/accounts')
    async def call(self, auth=TOKEN, query=b'', extra=()):
        h = [] if auth is None else [(b'authorization', ('Bearer '+auth).encode())]
        return await self.handler(Request({'type':'http','method':'POST','path':'/api/backup/accounts','query_string':query,'headers':h+list(extra),'scheme':'https','server':('fixture.invalid',443)}))
    async def test_encrypted_exact_fields(self):
        r = await self.call(); self.assertEqual(r.status_code,200)
        self.assertNotIn(ROW['email'].encode(),r.body)
        data=json.loads(b.decrypt(r.body,bytes.fromhex(KEY)))
        self.assertEqual(data['users'],[{k:ROW[k] for k in ('email','credits','password_hash')}])
        self.assertEqual(r.headers['x-backup-sha256'], hashlib.sha256(r.body).hexdigest())
        self.assertEqual(r.headers['cache-control'],'no-store')
    async def test_disabled(self):
        with patch.dict(os.environ,{'SITE_ACCOUNT_BACKUP_ENABLED':'0'}): self.assertEqual((await self.call()).status_code,404)
        self.assertEqual(self.pool.calls,0)
    async def test_bad_config(self):
        with patch.dict(os.environ,{'SITE_ACCOUNT_BACKUP_KEY':TOKEN}): self.assertEqual((await self.call()).status_code,404)
    async def test_invalid_auth(self):
        for auth in (None,'wrong','f'*64): self.assertEqual((await self.call(auth)).status_code,401)
        self.assertEqual(self.pool.calls,0)
    async def test_query_and_browser_and_body(self):
        self.assertEqual((await self.call(query=b'a=1')).status_code,400)
        for extra in (((b'origin',b'https://example.invalid'),),((b'content-length',b'1'),),((b'transfer-encoding',b'chunked'),)):
            self.assertEqual((await self.call(extra=extra)).status_code,400)
        self.assertEqual(self.pool.calls,0)
    async def test_rate_limit(self):
        self.assertEqual((await self.call()).status_code,200)
        self.assertEqual((await self.call()).status_code,429)
    async def test_invalid_row(self):
        self.pool.rows=[dict(ROW,password_hash='plaintext')]
        self.assertEqual((await self.call()).status_code,503)
    async def test_limit(self):
        with patch.object(b,'MAX_BYTES',100): self.assertEqual((await self.call()).status_code,503)
    async def test_no_pool(self):
        self.pool=None; self.assertEqual((await self.call()).status_code,503)
    def test_tamper_and_wrong_key(self):
        key=bytes.fromhex(KEY); data=b.encrypt(b'{}',key)
        self.assertNotEqual(data,b.encrypt(b'{}',key))
        for value,k in ((data[:-1]+bytes([data[-1]^1]),key),(data,bytes.fromhex(TOKEN))):
            with self.assertRaises(InvalidTag): b.decrypt(value,k)
