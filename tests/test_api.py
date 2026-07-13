"""End-to-end WebSocket test for the Transport Layer (Task 4, step 4.1).

We spin up a *real* uvicorn server in a background thread and connect with a
real ``websockets`` TCP client. This exercises the full path
(WebSocket <-> SessionManager <-> ClaudeProcess) without the concurrency
limitations of Starlette's synchronous ``TestClient`` portal, which cannot
simultaneously drive a background forward-task and the receive loop.

The backing CLI is a *deterministic* echo server (``python -c`` that reads one
line and echoes it) — the same stdin/stdout streaming path the real ``claude``
CLI uses, avoiding the GNU-readline flakiness of ``python -i`` under a synthetic
PTY.
"""
import json
import socket
import threading
import time

import pytest
import uvicorn
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect as ws_connect

import src.main as main_mod
from src.main import app

ECHO_SERVER = [
    "-c",
    "import sys; sys.stdout.write('READY\\n'); sys.stdout.flush(); "
    "line = sys.stdin.readline(); "
    "sys.stdout.write('GOT:' + line.strip() + '\\n'); sys.stdout.flush()",
]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def ws_url():
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.1)

    yield f"ws://127.0.0.1:{port}"

    server.should_exit = True
    thread.join(timeout=5)


def _recv(ws, timeout: float = 5.0) -> str:
    try:
        return ws.recv(timeout=timeout)
    except (TimeoutError, ConnectionClosed):
        return ""


def test_websocket_endpoint_echoes_input(ws_url, monkeypatch):
    monkeypatch.setattr(main_mod, "_default_command", lambda: "python")
    monkeypatch.setattr(main_mod, "_default_args", lambda: list(ECHO_SERVER))

    with ws_connect(f"{ws_url}/ws/sessions/session_abc") as ws:
        received = ""
        while "READY" not in received:
            chunk = _recv(ws)
            if not chunk:
                break
            received += chunk

        ws.send("hello_ws\n")

        deadline = time.time() + 10
        while "GOT:hello_ws" not in received and time.time() < deadline:
            received += _recv(ws)

        assert "READY" in received
        assert "GOT:hello_ws" in received


def test_unknown_command_sends_error_json(ws_url, monkeypatch):
    """If the spawned command cannot start, the client gets an error frame."""
    monkeypatch.setattr(
        main_mod, "_default_command", lambda: "this_command_does_not_exist_xyz"
    )
    monkeypatch.setattr(main_mod, "_default_args", lambda: [])

    with ws_connect(f"{ws_url}/ws/sessions/bad_cmd") as ws:
        msg = _recv(ws, timeout=5)
        assert msg
        payload = json.loads(msg)
        assert payload["type"] == "error"
