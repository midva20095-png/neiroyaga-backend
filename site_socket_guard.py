"""ASGI guard for authenticated website sockets. No cancellation of endpoint jobs."""
import asyncio

SCOPE_KEY = "site_session_guard"


class _Connection:
    def __init__(self, send):
        self.send = send
        self.lock = asyncio.Lock()
        self.claims = None
        self.closed = False

    async def close_locked(self, code=4401):
        if self.closed:
            return
        self.closed = True
        try:
            await self.send({"type": "websocket.close", "code": code})
        except Exception:
            pass

    async def close(self):
        async with self.lock:
            await self.close_locked()


class ActiveSocketGuard:
    def __init__(self, app, *, active, verify):
        self.app = app
        self.active = active
        self.verify = verify

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            return await self.app(scope, receive, send)
        connection = _Connection(send)
        scope[SCOPE_KEY] = connection
        self.active.add(connection)

        async def guarded_send(message):
            async with connection.lock:
                kind = message["type"]
                if connection.closed:
                    if kind == "websocket.close":
                        return
                    raise OSError("Session socket closed")
                if kind == "websocket.send" and connection.claims is not None:
                    if not await self.verify(connection.claims):
                        await connection.close_locked()
                        raise OSError("Session no longer valid")
                if kind == "websocket.close":
                    connection.closed = True
                await send(message)

        async def guarded_receive():
            if connection.closed:
                return {"type": "websocket.disconnect", "code": 4401}
            event = await receive()
            if connection.closed:
                return {"type": "websocket.disconnect", "code": 4401}
            return event

        try:
            await self.app(scope, guarded_receive, guarded_send)
        finally:
            self.active.discard(connection)
            scope.pop(SCOPE_KEY, None)


def bind_socket(websocket, claims):
    connection = websocket.scope.get(SCOPE_KEY)
    if connection is None or claims is None or connection.closed:
        return False
    connection.claims = claims
    return True


async def close_connections(active, fingerprints):
    """Close matching sockets only; never cancel a generation or its refund path."""
    targets = [c for c in tuple(active) if c.claims is not None
               and c.claims.fingerprint in fingerprints and not c.closed]
    if not targets:
        return
    await asyncio.gather(*(c.close() for c in targets), return_exceptions=True)
