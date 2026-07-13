"""Test configuration.

On Windows, ``asyncio.create_subprocess_exec`` *requires* the
``ProactorEventLoop``. Some pytest plugins can leave a Selector policy in
place, so we force the Proactor policy before any test loop is built. The test
modules additionally re-assert the Proactor policy and build their own loop
explicitly (see the ``_run`` helper) so the PTY/subprocess I/O is
deterministic and nothing is left to the plugin's loop setup.
"""
import asyncio
import sys


def pytest_configure(config):
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

