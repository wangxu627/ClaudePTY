"""Development launcher for the Claude Code PTY Server.

Usage:
    uv run python run.py                 # serves `python -i` (demo)
    CLAUDE_PTY_COMMAND=claude uv run python run.py   # serves real `claude`

Then connect a WebSocket client to ws://127.0.0.1:8000/ws/sessions/<id>.
"""
import os
import uvicorn

from src.main import app


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
