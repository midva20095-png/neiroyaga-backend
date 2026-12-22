"""Новые маршруты только службы поддержки. Старый /support/ws и история кабинета здесь не меняются.

Оба флага по умолчанию выключены. Черновики справочника наружу не отдаются.
Архив v2 не создаёт таблицы: если миграцию не применяли, маршруты отвечают 503 и живой чат остаётся.
"""
from __future__ import annotations

import os
import re
import uuid

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

import support_archive
import support_kb

router = APIRouter()


def _kb_off():
    return JSONResponse({"ok": False, "enabled": False}, status_code=404)


def _headers():
    return {"ETag": support_kb.etag(), "Cache-Control": "private, max-age=60"}


@router.get("/api/support/kb/categories")
def kb_categories():
    if not support_kb.enabled():
        return _kb_off()
    try:
        body = support_kb.categories_payload()
    except Exception:
        return JSONResponse({"ok": False, "enabled": True, "published": False, "error": "Справка сейчас недоступна"}, status_code=503)
    return JSONResponse(body, headers=_headers())


@router.get("/api/support/kb/articles")
def kb_articles(category: str = ""):
    if not support_kb.enabled():
        return _kb_off()
    if category and not re.fullmatch(r"[a-z0-9-]{0,32}", category):
        return JSONResponse({"ok": False, "error": "Неизвестная категория"}, status_code=400)
    try:
        body = support_kb.articles_payload(category)
    except Exception:
        return JSONResponse({"ok": False, "enabled": True, "published": False}, status_code=503)
    return JSONResponse(body, headers=_headers())


@router.get("/api/support/kb/articles/{slug}")
def kb_article(slug: str):
    if not support_kb.enabled():
        return _kb_off()
    try:
        body = support_kb.article_payload(slug)
    except Exception:
        return JSONResponse({"ok": False, "enabled": True, "published": False}, status_code=503)
    if not body:
        return JSONResponse({"ok": False, "error": "Статья не опубликована"}, status_code=404)
    return JSONResponse(body, headers=_headers())


@router.get("/api/support/kb/search")
def kb_search(request: Request, q: str = ""):
    if not support_kb.enabled():
        return _kb_off()
    if len(q) > 200:
        return JSONResponse({"ok": False, "error": "Слишком длинный запрос"}, status_code=400)
    who = _caller(request)
    if not support_kb.allow_search(who):
        return JSONResponse({"ok": False, "error": "Слишком много запросов"}, status_code=429)
    try:
        body = support_kb.search(q)
    except Exception:
        return JSONResponse({"ok": False, "enabled": True, "published": False}, status_code=503)
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.get("/api/support/kb/assets/{name}")
def kb_asset(name: str):
    if not support_kb.enabled():
        return _kb_off()
    path = support_kb.asset_file(name)
    if not path:
        return JSONResponse({"ok": False}, status_code=404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/api/support/kb/feedback")
async def kb_feedback(request: Request):
    if not support_kb.enabled():
        return _kb_off()
    who = _caller(request)
    if not support_kb.allow_search("fb:" + who, limit=20):
        return JSONResponse({"ok": False}, status_code=429)
    try:
        data = await request.json()
    except Exception:
        data = {}
    slug = str((data or {}).get("slug") or "")
    if not support_kb.feedback(slug):
        return JSONResponse({"ok": False}, status_code=404)
    return {"ok": True}


def _archive_off():
    return JSONResponse({"ok": False, "enabled": False}, status_code=404)


async def _pg_pool():
    if support_archive.memory_mode():
        return None
    try:
        import main
    except Exception:
        return None
    if not main.db_ready():
        return None
    pool = main.db_pool
    async with pool.acquire() as con:
        ready = await con.fetchval("SELECT to_regclass('public.support_case_v2')")
    return pool if ready else None


def _unavailable():
    return JSONResponse(
        {"ok": False, "archive": False, "error": "Архив v2 не включён в базе: миграцию не применяли"},
        status_code=503,
    )


async def _account_owner(authorization: str, *, socket=False):
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if not token:
        return ""
    import main
    email = await main.token_subject(token, socket=socket)
    if not email:
        return ""
    return main.support_acc_id(email)


def _caller(request: Request) -> str:
    try:
        import main
        return main._client_ip(request)
    except Exception:
        return request.client.host if request.client else "local"


@router.post("/api/support/v2/guest-session")
async def archive_guest_session(request: Request):
    if not support_archive.enabled():
        return _archive_off()
    if not support_archive.allow("guest:" + _caller(request), limit=20):
        return JSONResponse({"ok": False, "error": "Слишком много запросов"}, status_code=429)
    if support_archive.memory_mode():
        guest = support_archive.memory_store().create_guest()
    else:
        pool = await _pg_pool()
        if not pool:
            return _unavailable()
        async with pool.acquire() as con:
            guest = await support_archive.pg_create_guest(con)
    return {
        "ok": True,
        "case_id": guest["case_id"],
        "session_id": guest["session_id"],
        "secret": guest["secret"],
    }


def _attachment_dir():
    return os.getenv("SUPPORT_ATTACHMENT_DIR", "").strip()


def _attachment_from(data: dict):
    raw = data.get("attachment")
    if not raw:
        return None
    directory = _attachment_dir()
    if not directory:
        raise LookupError("dir")
    mime, blob = support_archive.parse_data_url(str(raw))
    key = support_archive.save_attachment(directory, mime, blob)
    with open(os.path.join(directory, key + ".type"), "w", encoding="utf-8") as handle:
        handle.write(mime)
    return key


async def _owns(case, authorization: str) -> bool:
    session_id, secret = support_archive.parse_guest_header(authorization)
    if session_id:
        return (
            case["owner_kind"] == "guest"
            and case["owner_key"] == session_id
            and support_archive.secret_matches(secret, case["guest_secret_hash"] or "")
        )
    owner = await _account_owner(authorization)
    return bool(owner) and case["owner_kind"] == "account" and support_archive._same(case["owner_key"], owner)


async def _open_pool_case(request: Request, case_id: str):
    pool = await _pg_pool()
    if not pool:
        return None, None
    auth = request.headers.get("authorization", "")
    session_id, secret = support_archive.parse_guest_header(auth)
    owner = "" if session_id else await _account_owner(auth)
    async with pool.acquire() as con:
        if session_id:
            case = await support_archive.pg_case_for_guest(con, session_id, secret)
            if case is None or (case_id and case["id"] != case_id):
                return pool, None
            return pool, case
        if owner and case_id:
            return pool, await support_archive.pg_case_for_account(con, owner, case_id)
    return pool, None


@router.post("/api/support/v2/account-case")
async def archive_account_case(request: Request):
    if not support_archive.enabled():
        return _archive_off()
    owner = await _account_owner(request.headers.get("authorization", ""))
    if not owner:
        return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
    if support_archive.memory_mode():
        store = support_archive.memory_store()
        case = store.active_account(owner)
        if case:
            return {"ok": True, "case_id": case["id"], "created": False, "status": case["status"]}
        case_id = store.create_account(owner)
        return {"ok": True, "case_id": case_id, "created": True, "status": "active"}
    pool = await _pg_pool()
    if not pool:
        return _unavailable()
    async with pool.acquire() as con:
        opened = await support_archive.pg_open_account(con, owner)
    return {"ok": True, "case_id": opened["case_id"], "created": opened["created"], "status": opened["status"]}


@router.get("/api/support/v2/history")
async def archive_history(request: Request, case_id: str = "", cursor: int = 0, limit: int = 40):
    if not support_archive.enabled():
        return _archive_off()
    if support_archive.memory_mode():
        store = support_archive.memory_store()
        case = await _owned_case(request, store, case_id)
        if case is None:
            return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
        rows, nxt = store.page(case, cursor, limit)
        return _history_body(case["id"], case["status"], rows, nxt)
    pool, case = await _open_pool_case(request, case_id)
    if not pool:
        return _unavailable()
    if case is None:
        return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
    async with pool.acquire() as con:
        rows, nxt = await support_archive.pg_page(con, case["id"], cursor, limit)
    return _history_body(case["id"], case["status"], rows, nxt)


@router.post("/api/support/v2/messages")
async def archive_message(request: Request):
    if not support_archive.enabled():
        return _archive_off()
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    case_id = str(data.get("case_id") or "")
    client_message_id = str(data.get("client_message_id") or "")
    body = str(data.get("body") or "")
    role = str(data.get("role") or "user")
    if role not in {"user", "operator"}:
        return JSONResponse({"ok": False, "error": "Сообщение не принято"}, status_code=400)
    live = data.get("channel") == "live" and role == "user"
    if not support_archive.allow("msg:" + _caller(request)):
        return JSONResponse({"ok": False, "error": "Слишком много запросов"}, status_code=429)
    try:
        attachment_key = _attachment_from(data)
    except LookupError:
        return JSONResponse({"ok": False, "error": "Каталог вложений v2 не включён"}, status_code=503)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Вложение не принято"}, status_code=400)
    if not support_archive.memory_mode():
        pool, case = await _open_pool_case(request, case_id)
        if not pool:
            return _unavailable()
        if case is None or case["id"] != case_id:
            return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
        async with pool.acquire() as con:
            try:
                message, created = await support_archive.pg_add_message(
                    con, case_id, client_message_id, body, live, attachment_key, role)
            except ValueError:
                return JSONResponse({"ok": False, "error": "Сообщение не принято"}, status_code=400)
            if live:
                await _drain(con)
        return _ack_body(message, created, case_id)
    store = support_archive.memory_store()
    case = await _owned_case(request, store, case_id)
    if case is None:
        return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
    try:
        message, created = store.add_message(
            case, client_message_id, role, body, live, attachment_key)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Сообщение не принято"}, status_code=400)
    if live:
        await _drain(store)
    return _ack_body(message, created, case["id"])


@router.post("/api/support/v2/close")
async def archive_close(request: Request):
    if not support_archive.enabled():
        return _archive_off()
    try:
        data = await request.json()
    except Exception:
        data = {}
    case_id = str((data or {}).get("case_id") or "")
    if not support_archive.memory_mode():
        pool, case = await _open_pool_case(request, case_id)
        if not pool:
            return _unavailable()
        if case is None or case["id"] != case_id:
            return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
        async with pool.acquire() as con:
            await support_archive.pg_close(con, case_id)
        return {"ok": True, "status": "closed", "case_id": case_id}
    store = support_archive.memory_store()
    case = await _owned_case(request, store, case_id)
    if case is None:
        return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
    store.close(case)
    return {"ok": True, "status": "closed", "case_id": case["id"]}


@router.get("/api/support/v2/attachments/{key}")
async def archive_attachment(request: Request, key: str):
    if not support_archive.enabled():
        return _archive_off()
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        return JSONResponse({"ok": False}, status_code=404)
    directory = _attachment_dir()
    if not directory:
        return JSONResponse({"ok": False}, status_code=404)
    path = os.path.join(directory, key)
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(directory) or not os.path.isfile(path):
        return JSONResponse({"ok": False}, status_code=404)
    auth = request.headers.get("authorization", "")
    if support_archive.memory_mode():
        store = support_archive.memory_store()
        message = next((item for item in store.messages if item.get("attachment_key") == key), None)
        case = store.cases.get(message["case_id"]) if message else None
        if not case or not await _owns(case, auth):
            return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
    else:
        pool = await _pg_pool()
        if not pool:
            return _unavailable()
        async with pool.acquire() as con:
            case = await support_archive.pg_attachment_case(con, key)
        if not case or not await _owns(case, auth):
            return JSONResponse({"ok": False, "error": "Нет доступа"}, status_code=403)
    mime = "application/octet-stream"
    type_path = path + ".type"
    if os.path.isfile(type_path):
        with open(type_path, encoding="utf-8") as handle:
            mime = handle.read().strip() or mime
    return FileResponse(path, media_type=mime)


async def _owned_case(request: Request, store, case_id: str):
    auth = request.headers.get("authorization", "")
    session_id, secret = support_archive.parse_guest_header(auth)
    if session_id:
        case = store.case_for_guest(session_id, secret)
        if case and (not case_id or case["id"] == case_id):
            return case
        return None
    owner = await _account_owner(auth)
    if owner and case_id:
        return store.case_for_account(owner, case_id)
    return None


@router.websocket("/support/v2/ws")
async def archive_ws(websocket: WebSocket):
    """Отдельный канал архива. Текущий /support/ws он не занимает и в Telegram сам ничего не шлёт."""
    if not support_archive.enabled():
        await websocket.close(code=1008)
        return
    await websocket.accept()
    memory = support_archive.memory_mode()
    pool = None
    if not memory:
        pool = await _pg_pool()
        if not pool:
            await websocket.send_json({"type": "unavailable", "ok": False})
            await websocket.close(code=1011)
            return
    store = support_archive.memory_store() if memory else None
    try:
        hello = await websocket.receive_json()
        case = await _ws_case(hello, memory, pool, store)
        if not case:
            await websocket.send_json({"type": "error", "ok": False})
            await websocket.close(code=1008)
            return
        if case["owner_kind"] == "account":
            import main
            if main.SESSION_REVOCATION_ENABLED:
                import site_session
                from site_socket_guard import bind_socket
                claims = site_session.claims(str(hello.get("token") or ""), main.APP_SECRET)
                if not bind_socket(websocket, claims):
                    await websocket.close(code=4401)
                    return
        await websocket.send_json({"type": "ready", "ok": True, "case_id": case["id"], "status": case["status"]})
        if "cursor" in hello:
            await _send_replay(websocket, memory, pool, store, case, hello.get("cursor"))
        while True:
            data = await websocket.receive_json()
            if case["owner_kind"] == "account":
                import main
                if main.SESSION_REVOCATION_ENABLED and not await _account_owner("Bearer " + str(hello.get("token") or ""), socket=True):
                    await websocket.close(code=4401)
                    return
            if data.get("type") == "sync":
                await _send_replay(websocket, memory, pool, store, case, data.get("cursor"))
                continue
            if data.get("type") == "delivered":
                try:
                    cursor = int(data.get("cursor") or 0)
                except (TypeError, ValueError):
                    await websocket.send_json({"type": "error", "ok": False})
                    continue
                if memory:
                    store.ack_client(case, cursor)
                else:
                    async with pool.acquire() as con:
                        await support_archive.pg_ack_client(con, case["id"], cursor)
                await websocket.send_json({"type": "delivery", "ok": True, "cursor": cursor})
                continue
            if data.get("type") == "close":
                if memory:
                    store.close(case)
                else:
                    async with pool.acquire() as con:
                        await support_archive.pg_close(con, case["id"])
                await websocket.send_json({"type": "closed", "ok": True, "case_id": case["id"]})
                break
            try:
                attachment_key = _attachment_from(data)
            except LookupError:
                await websocket.send_json({"type": "error", "ok": False, "error": "Каталог вложений v2 не включён"})
                continue
            except ValueError:
                await websocket.send_json({"type": "error", "ok": False})
                continue
            try:
                if memory:
                    message, created = store.add_message(
                        case, str(data.get("client_message_id") or ""), "user",
                        str(data.get("body") or ""), False, attachment_key)
                else:
                    async with pool.acquire() as con:
                        message, created = await support_archive.pg_add_message(
                            con, case["id"], str(data.get("client_message_id") or ""),
                            str(data.get("body") or ""), False, attachment_key)
            except ValueError:
                await websocket.send_json({"type": "error", "ok": False})
                continue
            await websocket.send_json({
                "type": "ack", "ok": True, "status": "accepted", "created": created,
                "message_id": message["id"], "client_message_id": message["client_message_id"],
            })
    except WebSocketDisconnect:
        return
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            return


async def _send_replay(websocket, memory, pool, store, case, cursor):
    try:
        cursor = int(cursor or 0)
    except (TypeError, ValueError):
        cursor = 0
    if memory:
        rows, nxt = store.page(case, cursor, 40)
    else:
        async with pool.acquire() as con:
            rows, nxt = await support_archive.pg_page(con, case["id"], cursor, 40)
    await websocket.send_json({
        "type": "replay",
        "messages": [_replay_item(row) for row in rows],
        "next_cursor": nxt,
    })


def _replay_item(row):
    created = row["created_at"]
    return {
        "id": row["id"],
        "client_message_id": row["client_message_id"],
        "role": row["role"],
        "body": row["body"] or "",
        "ts": created if isinstance(created, str) else created.isoformat(),
        "attachment_key": row["attachment_key"] if "attachment_key" in row.keys() and row["attachment_key"] else "",
    }


async def _ws_case(hello, memory, pool, store):
    session_id = str(hello.get("session_id") or "")
    secret = str(hello.get("secret") or "")
    token = str(hello.get("token") or "")
    if session_id:
        if memory:
            return store.case_for_guest(session_id, secret)
        async with pool.acquire() as con:
            return await support_archive.pg_case_for_guest(con, session_id, secret)
    if not token:
        return None
    owner = await _account_owner("Bearer " + token, socket=True)
    if not owner:
        return None
    if memory:
        case = store.active_account(owner)
        if case:
            return case
        case_id = store.create_account(owner)
        return store.cases[case_id]
    async with pool.acquire() as con:
        opened = await support_archive.pg_open_account(con, owner)
        return await support_archive.pg_case_for_account(con, owner, opened["case_id"])


async def _drain(target):
    """Забирает telegram-outbox только если включены и доставка, и явный отправитель. Сам в бот не ходит."""
    sender = support_archive.telegram_sender
    if not support_archive.deliver_enabled() or sender is None:
        return None
    if isinstance(target, support_archive.MemoryArchive):
        return support_archive.deliver_telegram(target, sender)
    return await support_archive.pg_deliver_telegram(target, sender)


def new_client_message_id() -> str:
    return str(uuid.uuid4())


def _history_body(case_id, status, rows, nxt):
    messages = []
    for row in rows:
        created = row["created_at"]
        item = {
            "id": row["id"],
            "client_message_id": row["client_message_id"],
            "role": row["role"],
            "body": row["body"] or "",
            "ts": created if isinstance(created, str) else created.isoformat(),
            "status": row["status"] if "status" in row.keys() else "accepted",
        }
        if "attachment_key" in row.keys() and row["attachment_key"]:
            item["attachment_key"] = row["attachment_key"]
        messages.append(item)
    return {"ok": True, "case_id": case_id, "status": status, "messages": messages, "next_cursor": nxt}


def _ack_body(message, created, case_id):
    return {
        "ok": True,
        "status": "accepted",
        "created": created,
        "message_id": message["id"],
        "client_message_id": message["client_message_id"],
        "case_id": case_id,
    }
