"""Session Layer — :class:`SessionManager`.

A single, process-wide registry that maps ``session_id -> ClaudeProcess``.
It owns the lifecycle of every PTY process and guarantees that a disconnect
or a crash cannot leave an orphaned (zombie) child behind.

Adheres to the SDD "direct takeover / reuse" policy (§5.3): connecting to an
already-open ``session_id`` returns the live process instead of rejecting.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from .pty_process import ClaudeProcess


class SessionManager:
    """In-memory registry of active Claude PTY sessions."""

    def __init__(self) -> None:
        self._sessions: Dict[str, ClaudeProcess] = {}

    async def create_session(
        self,
        session_id: str,
        command: str = "claude",
        args: Optional[List[str]] = None,
    ) -> ClaudeProcess:
        """Create (or reuse) a session and start its child process.

        If ``session_id`` already exists, the existing live process is
        returned untouched — implementing the SDD takeover strategy.
        """
        existing = self._sessions.get(session_id)
        if existing is not None:
            return existing

        proc = ClaudeProcess(command=command, args=args or [])
        await proc.start()
        self._sessions[session_id] = proc
        return proc

    def get_session(self, session_id: str) -> Optional[ClaudeProcess]:
        """Return the process for ``session_id`` or ``None`` if unknown."""
        return self._sessions.get(session_id)

    def has_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    async def close_session(self, session_id: str) -> None:
        """Remove a session and terminate its child process (if any)."""
        proc = self._sessions.pop(session_id, None)
        if proc is not None:
            await proc.close()

    async def close_all(self) -> None:
        """Terminate every session — used on graceful shutdown."""
        ids = list(self._sessions.keys())
        for sid in ids:
            await self.close_session(sid)

    def active_sessions(self) -> List[str]:
        return list(self._sessions.keys())
