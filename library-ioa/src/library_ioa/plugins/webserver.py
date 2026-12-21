from __future__ import annotations

import time
from dataclasses import dataclass
from threading import Thread
from typing import Any

from mas.runtime.aio import new_thread


@dataclass
class UvicornHandle:
    server: Any
    thread: Thread

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def wait_started(self, timeout: float | None = None) -> None:
        """Return once the server accepts connections; raise ``OSError`` when it ended without ever doing so.

        ``serve_background`` returns at once, so a port that is taken or a lifespan that fails shows only here: uvicorn
        stops the server thread and the handle would otherwise look like a live server. The wait is on the server's
        own state (started, or its thread ended), not on a probe of the port, which could answer for another process.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.server.started:
            if not self.thread.is_alive():
                raise OSError(
                    "the server stopped before it started: its port is taken or its application failed to start"
                )
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"the server did not start within {timeout:.0f}s")
            self.thread.join(0.005)


class UvicornWebServer:
    """Generic ASGI webserver plugin backed by Uvicorn."""

    def serve_blocking(self, app: Any, *, host: str, port: int) -> None:
        import uvicorn

        uvicorn.run(app, host=host, port=port)

    async def serve_async(self, app: Any, *, host: str, port: int) -> None:
        import uvicorn

        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
        await server.serve()

    def serve_background(self, app: Any, *, host: str, port: int) -> UvicornHandle:
        import uvicorn

        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
        server.install_signal_handlers = False

        def run() -> None:
            try:
                server.run()
            except SystemExit:  # uvicorn's way to say it could not start; wait_started reports it to the caller
                pass

        thread = new_thread(target=run, daemon=True)
        thread.start()
        return UvicornHandle(server=server, thread=thread)
