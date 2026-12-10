from __future__ import annotations

import asyncio
import contextlib
import json
import time

import jwt
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from atlas.api.deps import user_from_token
from atlas.core.security import decode_token
from atlas.services.system import system_status

router = APIRouter()
CHANNELS = {"status", "signals", "market", "feed"}
MAX_MESSAGE_CHARS = 4096
AUTH_TIMEOUT_S = 10
CLOSE_UNAUTHORIZED = 4401
CLOSE_POLICY = 1008


class _Unauthorized(Exception):
    pass


async def _authenticate(app, token: object):
    """Return (user, status, token expiry as unix time) or raise _Unauthorized."""
    if not isinstance(token, str):
        raise _Unauthorized
    try:
        async with app.state.db.sessionmaker() as session:
            user = await user_from_token(token, app.state.settings, session)
            status = await system_status(session, app.state.settings, getattr(app.state, "feed_registry", None))
        exp = float(decode_token(app.state.settings, token, expected_kind="access")["exp"])
    except (HTTPException, jwt.InvalidTokenError, KeyError, ValueError) as e:
        raise _Unauthorized from e
    return user, status, exp


def _parse(text: str) -> dict | None:
    if len(text) > MAX_MESSAGE_CHARS:
        return None
    try:
        msg = json.loads(text)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) else None


@router.websocket("/ws")
async def ws(websocket: WebSocket):
    """Protocol (JSON text frames):
    client -> {"type":"auth","token":"<access token>"} (must be first, within 10s; may be repeated later
              with a fresh token to extend the connection)
    client -> {"type":"subscribe","channels":["status","signals"]}
    client -> {"type":"ping"}                    server -> {"type":"pong"}
    server -> {"type":"hello", "status": {...}} after auth, then events for subscribed channels.
    The server closes with 4401 when the access token expires, so a connection never outlives
    the credentials that opened it."""
    app = websocket.app
    await websocket.accept()
    try:
        first = _parse(await asyncio.wait_for(websocket.receive_text(), timeout=AUTH_TIMEOUT_S))
        if first is None or first.get("type") != "auth":
            raise _Unauthorized
        user, status, expires_at = await _authenticate(app, first.get("token"))
    except (TimeoutError, _Unauthorized):
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return
    except WebSocketDisconnect:
        return

    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=1000)
    subscribed: set[str] = {"status"}

    def on_event(event: dict) -> None:
        if event.get("type") in subscribed:
            with contextlib.suppress(asyncio.QueueFull):  # a slow client drops events, never blocks the hub
                queue.put_nowait(event)

    unsubscribe = app.state.hub.subscribe(on_event)
    await websocket.send_json({"type": "hello", "user": user.email, "status": status})

    async def sender() -> None:
        while True:
            await websocket.send_json(await queue.get())

    send_task = asyncio.create_task(sender())
    try:
        while True:
            remaining = expires_at - time.time()
            if remaining <= 0:
                await websocket.close(code=CLOSE_UNAUTHORIZED, reason="token expired")
                return
            try:
                text = await asyncio.wait_for(websocket.receive_text(), timeout=remaining)
            except TimeoutError:
                continue  # loop re-checks expiry and closes
            msg = _parse(text)
            if msg is None:
                await websocket.send_json({"type": "error", "message": "messages must be JSON objects (max 4 KB)"})
                continue
            kind = msg.get("type")
            if kind == "ping":
                await websocket.send_json({"type": "pong"})
            elif kind == "subscribe":
                channels = msg.get("channels")
                if not isinstance(channels, list) or not all(isinstance(c, str) for c in channels):
                    await websocket.send_json({"type": "error", "message": "'channels' must be a list of strings"})
                    continue
                subscribed |= {c for c in channels if c in CHANNELS}
                await websocket.send_json({"type": "subscribed", "channels": sorted(subscribed)})
            elif kind == "auth":
                try:
                    new_user, _, expires_at = await _authenticate(app, msg.get("token"))
                except _Unauthorized:
                    await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
                    return
                if new_user.id != user.id:
                    await websocket.close(code=CLOSE_POLICY, reason="token belongs to another user")
                    return
                await websocket.send_json({"type": "reauthenticated"})
            else:
                await websocket.send_json({"type": "error", "message": "unknown message type"})
    except WebSocketDisconnect:
        pass
    finally:
        unsubscribe()
        send_task.cancel()
