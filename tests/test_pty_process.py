"""RED test for the Process Layer (Task 2, step 2.1).

Mirrors the SDD's TDD scenario: a `python` interactive process stands in for
the real `claude` CLI so the PTY streaming contract can be verified without
the binary.

Note: these tests own their event loop explicitly via the ``_run`` helper
(forcing the Windows ProactorEventLoop that ``create_subprocess_exec``
requires) instead of relying on pytest-asyncio's per-test loop. This also
avoids ``asyncio.to_thread`` for stdin writes — offloading a non-blocking
buffer op to the default ``ThreadPoolExecutor`` would leave its worker threads
blocked on the work queue and stall the test runner at process exit on Windows.
"""
import asyncio
import sys

from src.pty_process import ClaudeProcess, detect_backend


def _run(coro):
    """Own the event loop explicitly.

    On Windows, pytest-asyncio/anyio can leave a SelectorEventLoop policy in
    place, and ``asyncio.create_subprocess_exec`` silently misbehaves (hangs
    during spawn/teardown) under anything but the ProactorEventLoop. Building
    the loop ourselves guarantees the right policy regardless of pytest's
    plugin ordering.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        asyncio.set_event_loop(None)
        loop.close()


async def _lifecycle_and_stream():
    # 1. Instantiate the process, mocking the CLI with a python interpreter.
    process = ClaudeProcess(
        command="python",
        args=[
            "-c",
            "import sys; print('INIT'); line = sys.stdin.readline(); print('ECHO:', line.strip())",
        ],
    )
    await process.start()

    gen = process.read_generator()
    try:
        # 2. Read the first initialization output.
        first_output = await gen.__anext__()
        assert "INIT" in first_output

        # 3. Write to stdin.
        await process.write("hello_pty\n")

        # Read the response to our input.
        second_output = await gen.__anext__()
        assert "ECHO: hello_pty" in second_output
    finally:
        try:
            await gen.aclose()
        except Exception:
            pass

    # 4. Cleanup / release.
    await process.close()


def test_claude_process_lifecycle_and_stream():
    _run(_lifecycle_and_stream())


def test_backend_is_autodetected():
    # Sanity: a backend is always selected (never crashes on import) and the
    # process object wires it up without spawning a child.
    assert detect_backend() in {"pexpect", "winpty", "async"}
    proc = ClaudeProcess(command="python", args=["--version"])
    assert proc.backend_name  # non-empty
    assert proc.backend_name == detect_backend()
    # A freshly constructed process has no live backend child yet.
    assert proc._backend.is_alive() is False
