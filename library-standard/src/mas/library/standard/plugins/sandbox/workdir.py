#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Workdir execute-sandbox plugin — isolation around envelope execute."""

from __future__ import annotations

import asyncio
import contextvars
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from mas.runtime import hostenv

T = TypeVar("T")

# The working directory and the environment belong to the whole process, so two calls cannot be inside a
# sandbox at once: calls are taken one after the other, across threads and event loops. A call made from inside a
# running call goes straight in, whatever task or thread it is on: the marker below lives in the context, which a
# task made with ``gather`` or ``create_task`` and a thread made with ``to_thread`` inherit (so a body that awaits
# sub-tools which use the sandbox again does not wait for itself).
_PROCESS = threading.Lock()
_INSIDE: contextvars.ContextVar[bool] = contextvars.ContextVar("mas_workdir_inside", default=False)


async def _acquire() -> None:
    """Take the process lock without blocking the event loop (another loop thread may hold it), and cancel-safely."""
    while not _PROCESS.acquire(blocking=False):
        await asyncio.sleep(0.002)


class WorkdirSandbox:
    """Tools see ``root`` as cwd / ``MAS_EXECUTE_ROOT``. Host stays outside.

    It changes the working directory and the environment of the process, and nothing else: a body that writes by an
    absolute path, or by climbing out with ``..``, writes outside ``root``. A body cannot be confined from inside its
    own process, so this sandbox says so (``confines_writes = False``) rather than promise it.
    """

    name = "workdir"
    isolates = True  # the body runs in a place of its own
    confines_writes = False

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def run(self, fn: Callable[[], T], *, tool_name: str = "") -> T:
        if _INSIDE.get():  # nested in a running call
            return self._enter_sync(fn)
        if not _PROCESS.acquire(blocking=False):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                _PROCESS.acquire()  # a plain thread: wait its turn
            else:
                raise RuntimeError(
                    "workdir sandbox: a synchronous call on an event loop thread cannot wait for an awaiting call "
                    "that is inside the sandbox (it would block the loop that call needs); use arun"
                )
        token = _INSIDE.set(True)
        try:
            return self._enter_sync(fn)
        finally:
            _INSIDE.reset(token)
            _PROCESS.release()

    def _enter_sync(self, fn: Callable[[], T]) -> T:
        previous = os.getcwd()
        os.chdir(self.root)
        try:
            with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
                return fn()
        finally:
            os.chdir(previous)

    async def arun(self, fn: Callable[[], Any], *, tool_name: str = "") -> Any:
        if _INSIDE.get():  # nested in a running call, here or in a task or thread it started
            return await self._enter(fn)
        await _acquire()
        token = _INSIDE.set(True)
        try:
            return await self._enter(fn)
        finally:
            _INSIDE.reset(token)
            _PROCESS.release()

    async def _enter(self, fn: Callable[[], Any]) -> Any:
        previous = os.getcwd()
        os.chdir(self.root)
        try:
            with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
                return await fn()
        finally:
            os.chdir(previous)
