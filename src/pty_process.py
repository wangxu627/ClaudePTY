"""Process Layer — :class:`ClaudeProcess`.

A thin, *async-first* wrapper around a single PTY-backed CLI process. The
public surface (``start`` / ``write`` / ``read_generator`` / ``close``) is
kept identical regardless of which low-level PTY engine is in use, so the
rest of the system never has to care about the platform.

Backend selection (best-effort, auto-detected at construction time):

* **POSIX**  -> ``pexpect``  (the SDD-specified engine, true PTY)
* **Windows** -> ``winpty``  (ConPTY; ``pywinpty`` exposes it as ``winpty``)
* **Fallback** -> ``asyncio`` subprocess (no native TTY libs available)

Why a real PTY and not a plain pipe?  Because tools such as ``python -i`` or
``claude`` switch to *line-buffered / raw* mode only when attached to a TTY.
A bare pipe would deadlock or block-buffer output, breaking the streaming
contract the WebSocket transport relies on.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from typing import AsyncGenerator, List, Optional


def detect_backend() -> str:
    """Return the name of the best available PTY backend for this platform.

    * **POSIX**  -> ``pexpect``  (the SDD-specified engine, true PTY)
    * **Windows** -> ``async``   (reliable asyncio subprocess)

    Why not ``winpty`` by default on Windows?  In this environment the
    ``winpty``/ConPTY agent adds a multi-second delay before child stdout is
    delivered and its ``isalive()``/``iseof()`` reflect the *agent*, not the
    child, making low-latency streaming and reliable termination impossible.
    The true-PTY backend is still available via ``CLAUDE_PTY_BACKEND=winpty``
    for environments where it behaves correctly.
    """
    override = os.getenv("CLAUDE_PTY_BACKEND")
    if override in _BACKENDS:
        return override

    if sys.platform != "win32":
        try:
            import pexpect  # noqa: F401

            return "pexpect"
        except Exception:  # pragma: no cover - platform dependent
            pass
    return "async"


class _PtyBackend:
    """Internal protocol every backend implements."""

    def start(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def write(self, text: str) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    async def read_nonblocking(self, timeout: float = 1.0) -> str:  # pragma: no cover
        raise NotImplementedError

    def is_alive(self) -> bool:  # pragma: no cover - interface
        raise NotImplementedError

    def terminate(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    @property
    def pid(self) -> Optional[int]:  # pragma: no cover - interface
        return None


class _PexpectBackend(_PtyBackend):
    """POSIX backend using ``pexpect.spawn`` (SDD-specified)."""

    def __init__(self, command: str, args: List[str]) -> None:
        self.command = command
        self.args = args
        self.child = None
        self._pexpect = None

    async def start(self) -> None:
        import pexpect

        self._pexpect = pexpect
        self.child = await asyncio.to_thread(
            pexpect.spawn,
            self.command,
            self.args,
            encoding="utf-8",
            echo=False,
        )
        self.child.setecho(False)

    def write(self, text: str) -> None:
        if self.child is not None and self.child.isalive():
            self.child.send(text)

    async def read_nonblocking(self, timeout: float = 1.0) -> str:
        # pexpect's read is blocking -> offload to a worker thread so we never
        # stall the asyncio event loop.
        try:
            return await asyncio.to_thread(
                self.child.read_nonblocking, 4096, timeout
            )
        except (self._pexpect.TIMEOUT, self._pexpect.EOF):
            return ""
        except Exception:  # pragma: no cover - defensive
            return ""

    def is_alive(self) -> bool:
        return bool(self.child is not None and self.child.isalive())

    def terminate(self) -> None:
        if self.child is not None:
            try:
                self.child.close(force=True)
            except Exception:  # pragma: no cover - defensive
                pass

    @property
    def pid(self) -> Optional[int]:
        return self.child.pid if self.child is not None else None


class _WinptyBackend(_PtyBackend):
    """Windows backend using ``winpty`` (ConPTY).

    Notes on winpty quirks handled here:
    * ``PTY.read(blocking=False)`` returns immediately (str or bytes).
    * ``isalive()`` / ``iseof()`` reflect the *agent*, not the child, so we
      probe the child pid directly via ``os.kill(pid, 0)`` for liveness.
    * There is no ``close()``; we terminate the child pid and cancel I/O.
    """

    def __init__(self, command: str, args: List[str]) -> None:
        self.command = command
        self.args = args
        self.child = None
        self._winpty = None
        self._pid: Optional[int] = None

    async def start(self) -> None:
        import winpty

        self._winpty = winpty
        cmdline = subprocess.list2cmdline([self.command, *self.args])
        self.child = await asyncio.to_thread(self._spawn, cmdline)
        self._pid = self.child.pid

    def _spawn(self, cmdline: str):
        child = self._winpty.PTY(80, 24)
        child.spawn(cmdline)
        return child

    def write(self, text: str) -> None:
        if self.child is None:
            return
        data = text.encode("utf-8") if isinstance(text, str) else text
        try:
            self.child.write(data)
        except Exception:  # pragma: no cover - defensive
            pass

    async def read_nonblocking(self, timeout: float = 1.0) -> str:
        try:
            return await asyncio.to_thread(self._nb_read)
        except Exception:  # pragma: no cover - defensive
            return ""

    def _nb_read(self) -> str:
        out = self.child.read(blocking=False)
        if out is None:
            return ""
        if isinstance(out, (bytes, bytearray)):
            return bytes(out).decode("utf-8", errors="replace")
        return out

    def is_alive(self) -> bool:
        if self.child is None or self._pid is None:
            return False
        try:
            # signal 0 => only check existence, never actually signal.
            os.kill(self._pid, 0)
            return True
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):  # exists but not killable -> still alive
            return True

    def terminate(self) -> None:
        if self.child is None:
            return
        if self._pid is not None:
            try:
                os.kill(self._pid, signal.SIGTERM)
            except Exception:  # pragma: no cover - defensive
                pass
        try:
            self.child.cancel_io()
        except Exception:  # pragma: no cover - defensive
            pass


class _AsyncBackend(_PtyBackend):
    """Fallback backend using :mod:`asyncio` subprocess pipes.

    Used only when no native PTY library is available. Not a true TTY, but
    keeps the service runnable everywhere (e.g. minimal CI images).
    """

    def __init__(self, command: str, args: List[str]) -> None:
        self.command = command
        self.args = args
        self.proc = None

    async def start(self) -> None:
        # Force line-buffered/unbuffered stdout for the child. Without this, a
        # program attached to a *pipe* (not a TTY) block-buffers its output,
        # so the first `read()` would hit EOF with everything still buffered.
        # `claude` already flushes; this mostly helps `python -c` style mocks.
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        self.proc = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

    def write(self, text: str) -> None:
        if self.proc is not None and self.proc.stdin is not None:
            # StreamWriter.write() hands the bytes to the transport immediately;
            # no explicit drain() is needed for the small payloads a CLI sends.
            self.proc.stdin.write(text.encode("utf-8"))

    async def read_nonblocking(self, timeout: float = 1.0) -> str:
        if self.proc is None or self.proc.stdout is None:
            return ""
        # NOTE: we must NOT use ``self.proc.stdout.read(4096)`` here. That call
        # blocks until it has accumulated 4 KiB *or* hits EOF, which never
        # happens for interactive/line-buffered programs (e.g. ``python -i``'s
        # ``>>> `` prompt, or a one-line ``print`` before reading stdin) — they
        # emit a few bytes and then wait for input. Waiting for 4 KiB would make
        # us always time out and silently drop the output, deadlocking any
        # caller that reads-then-writes.
        #
        # Instead: prime with a single-byte read (bounded by ``timeout``), then
        # drain every additional byte that is already buffered using a tiny
        # per-byte timeout so we return as soon as the current burst is fully
        # captured without blocking for the next one. 1-byte reads are perfectly
        # adequate for the small, bursty payloads a CLI REPL produces.
        try:
            first = await asyncio.wait_for(self.proc.stdout.read(1), timeout)
        except asyncio.TimeoutError:
            return ""
        if not first:  # EOF
            return ""
        buf = bytearray(first)
        while True:
            try:
                more = await asyncio.wait_for(self.proc.stdout.read(1), 0.03)
            except asyncio.TimeoutError:
                break  # no more bytes currently available
            if not more:  # EOF
                break
            buf.extend(more)
        return bytes(buf).decode("utf-8", errors="replace")

    def is_alive(self) -> bool:
        return bool(self.proc is not None and self.proc.returncode is None)

    async def terminate(self) -> None:
        if self.proc is None:
            return
        if self.proc.returncode is None:
            try:
                self.proc.terminate()
            except Exception:  # pragma: no cover - defensive
                pass
        # Reap the child. Waiting lets asyncio release the subprocess
        # transport so the surrounding event loop can shut down cleanly.
        try:
            await self.proc.wait()
        except Exception:  # pragma: no cover - defensive
            pass


_BACKENDS = {
    "pexpect": _PexpectBackend,
    "winpty": _WinptyBackend,
    "async": _AsyncBackend,
}


class ClaudeProcess:
    """Single PTY-bound CLI process with an async streaming interface.

    The class is intentionally decoupled from any web framework: it knows
    nothing about WebSockets or sessions. All orchestration lives in the
    :class:`~src.session_manager.SessionManager` and the transport layer.
    """

    def __init__(
        self,
        command: str = "claude",
        args: Optional[List[str]] = None,
        backend: Optional[str] = None,
    ) -> None:
        self.command = command
        self.args: List[str] = list(args) if args else []
        self._backend_name = backend or detect_backend()
        self._backend: _PtyBackend = _BACKENDS[self._backend_name](
            self.command, self.args
        )

    @property
    def backend_name(self) -> str:
        return self._backend_name

    async def start(self) -> None:
        """Spawn the underlying child process."""
        await self._backend.start()

    async def write(self, text: str) -> None:
        """Write ``text`` to the child's stdin (transparent pass-through).

        The backend ``write`` is a cheap, non-blocking buffer operation (it just
        hands bytes to the pipe transport), so we call it directly on the event
        loop rather than offloading to a worker thread. That avoids spawning a
        background thread whose join can stall the host test runner at shutdown
        on Windows.
        """
        self._backend.write(text)

    async def read_generator(self) -> AsyncGenerator[str, None]:
        """Yield output chunks from stdout until the process exits.

        Implemented as an async generator so the transport layer can simply
        ``async for chunk in proc.read_generator()``. Busy-waiting is avoided
        by yielding to the event loop when no data is currently available.
        """
        while self._backend.is_alive():
            try:
                chunk = await self._backend.read_nonblocking(timeout=1.0)
            except Exception:  # pragma: no cover - defensive
                break
            if chunk:
                yield chunk
            else:
                await asyncio.sleep(0.02)
        # Drain any final buffered output.
        try:
            tail = await self._backend.read_nonblocking(timeout=0.2)
            if tail:
                yield tail
        except Exception:  # pragma: no cover - defensive
            pass

    async def close(self) -> None:
        """Gracefully (then forcibly) terminate the child and release FDs."""
        if asyncio.iscoroutinefunction(self._backend.terminate):
            await self._backend.terminate()
        else:
            await asyncio.to_thread(self._backend.terminate)
