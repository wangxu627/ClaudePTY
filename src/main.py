"""Transport Layer — FastAPI WebSocket application.

Exposes ``/ws/sessions/{session_id}`` which bridges a browser/IDE terminal
to a :class:`~src.pty_process.ClaudeProcess` over a raw text stream.

Protocol (see DESIGN.md §4):
  * Client -> Server : raw text, forwarded verbatim to the child's stdin.
  * Server -> Client : raw stdout chunks from the child process.
  * Server -> Client (error): ``{"type": "error", "message": "..."}``.

The transport layer is deliberately thin: it only wires the WebSocket to the
session manager and never inspects the CLI payload.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Optional

from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .session_manager import SessionManager

# Serve the bundled Web GUI (see static/). STATIC_DIR lives at <project>/static.
_STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")

# Demo command. Override with env to point at the real Claude CLI, e.g.
#   CLAUDE_PTY_COMMAND=claude  CLAUDE_PTY_ARGS=""
def _default_command() -> str:
    return os.getenv("CLAUDE_PTY_COMMAND", "python")


def _default_args() -> list[str]:
    raw = os.getenv("CLAUDE_PTY_ARGS")
    return raw.split() if raw else ["-i"]


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    # Graceful shutdown: terminate every live PTY session.
    await manager.close_all()


app = FastAPI(title="Claude Code PTY Server", version="0.1.0", lifespan=_lifespan)
manager = SessionManager()

# Web GUI: serve static assets and the single-page app at "/".
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(os.path.join(_STATIC_DIR, "index.html"))


def _error(message: str) -> str:
    return json.dumps({"type": "error", "message": message}, ensure_ascii=False)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "active_sessions": len(manager.active_sessions())}


@app.get("/sessions")
async def list_sessions() -> dict:
    return {"sessions": manager.active_sessions()}


@app.websocket("/ws/sessions/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str) -> None:
    await websocket.accept()

    try:
        proc = await manager.create_session(
            session_id, command=_default_command(), args=_default_args()
        )
    except Exception as exc:  # e.g. command not found
        await websocket.send_text(_error(f"Session initialization failed: {exc}"))
        await websocket.close()
        return

    # Guard so cleanup runs exactly once even if both the recv loop and the
    # forward task try to tear the session down concurrently.
    cleaned_up = asyncio.Event()

    async def cleanup() -> None:
        if cleaned_up.is_set():
            return
        cleaned_up.set()
        task.cancel()
        try:
            await manager.close_session(session_id)
        except Exception:
            pass

    async def forward_stdout() -> None:
        """Stream child stdout to the client until the process exits."""
        try:
            async for chunk in proc.read_generator():
                await websocket.send_text(chunk)
        except WebSocketDisconnect:  # client gone mid-stream
            return
        except Exception:
            return
        # Generator exhausted => child process exited.
        try:
            await websocket.send_text(
                json.dumps({"type": "system", "message": "Process exited"}, ensure_ascii=False)
            )
        except Exception:
            pass

    task = asyncio.create_task(forward_stdout())

    try:
        while True:
            data = await websocket.receive_text()
            await proc.write(data)
    except WebSocketDisconnect:
        pass
    finally:
        await cleanup()
        try:
            await websocket.close()
        except Exception:
            pass
