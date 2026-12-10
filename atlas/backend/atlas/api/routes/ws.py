from __future__ import annotations

import asyncio
import contextlib
import json

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from atlas.api.deps import user_from_token
from atlas.services.system import system_status

router = APIRouter()
CHANNELS = {"status", "signals", "market"}


@router.websocket("/ws")
async def ws(websocket: WebSocket):
    """Protocol (JSON text frames):
    client -> {"type":"auth","token":"<access token>"} (must be first, within 10s)
    client -> {"type":"subscribe","channels":["status","signals"]}
    client -> {"type":"ping"}                    server -> {"type":"pong"}
    server -> {"type":"hello", "status": {...}} after auth, then events for subscribed channels."""
    app = websocket.app
    await websocket.accept()
    try:
        first = json.loads(await asyncio.wait_for(websocket.receive_text(), timeout=10))
        if first.get("type") != "auth":
            raise ValueError
        async with app.state.db.sessionmaker() as session:
            user = await user_from_token(str(first.get("token", "")), app.state.settings, session)
            status = await system_status(session, app.state.settings)
    except (TimeoutError, ValueError, HTTPException, json.JSONDecodeError):
        await websocket.close(code=4401, reason="unauthorized")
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
            msg = json.loads(await websocket.receive_text())
            kind = msg.get("type")
            if kind == "ping":
                await websocket.send_json({"type": "pong"})
            elif kind == "subscribe":
                wanted = {c for c in msg.get("channels", []) if c in CHANNELS}
                subscribed |= wanted
                await websocket.send_json({"type": "subscribed", "channels": sorted(subscribed)})
            else:
                await websocket.send_json({"type": "error", "message": f"unknown message type '{kind}'"})
    except (WebSocketDisconnect, json.JSONDecodeError):
        pass
    finally:
        unsubscribe()
        send_task.cancel()
