"""RED test for the Session Layer (Task 3, step 3.1).

Driven via the ``_run`` helper (owning an explicit Proactor event loop) to keep
event-loop teardown deterministic on Windows — see ``test_pty_process.py`` for
the rationale.
"""
import asyncio
import sys

from src.session_manager import SessionManager


def _run(coro):
    """Own the event loop explicitly (see ``test_pty_process.py`` rationale)."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        asyncio.set_event_loop(None)
        loop.close()


async def _crud():
    manager = SessionManager()
    session_id = "test_user_session_1"

    # Create and fetch.
    proc = await manager.create_session(session_id, command="python", args=["-V"])
    assert proc is not None

    fetched_proc = manager.get_session(session_id)
    assert fetched_proc == proc

    # Close and cleanup.
    await manager.close_session(session_id)
    assert manager.get_session(session_id) is None


async def _takeover_reuses_existing():
    """SDD §5.3: reconnecting to an open session_id reuses the live process."""
    manager = SessionManager()
    sid = "reuse_me"

    first = await manager.create_session(sid, command="python", args=["-i"])
    second = await manager.create_session(sid, command="python", args=["-i"])
    assert first is second  # same underlying process
    assert manager.has_session(sid)

    await manager.close_session(sid)
    assert manager.get_session(sid) is None


def test_session_manager_crud():
    _run(_crud())


def test_session_takeover_reuses_existing():
    _run(_takeover_reuses_existing())
