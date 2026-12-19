#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A SLIM node as its own process: ``python -m library_ioa.plugins.slim.node --listen 127.0.0.1:46357``.

Plain (insecure) only on a loopback address; any other address needs ``--tls-cert`` and ``--tls-key``.
Runs until SIGTERM or SIGINT, then stops the server and exits 0. Reads no environment.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from collections.abc import Sequence

from mas.runtime.secrets import is_loopback_host


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m library_ioa.plugins.slim.node", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument("--listen", default="127.0.0.1:46357", help="HOST:PORT to serve on")
    parser.add_argument("--name", default="mas-slim-node", help="name of the node's service")
    parser.add_argument("--tls-cert", default="", help="certificate file (required off loopback)")
    parser.add_argument("--tls-key", default="", help="private key file (required off loopback)")
    return parser


def main(argv: Sequence[str] | None = None, *, stop: threading.Event | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    host = args.listen.rpartition(":")[0]
    if not host or not args.listen.rpartition(":")[2].isdigit():
        parser.error(f"--listen must be HOST:PORT, got {args.listen!r}")
    secure = bool(args.tls_cert or args.tls_key)
    if secure and not (args.tls_cert and args.tls_key):
        parser.error("--tls-cert and --tls-key go together")
    if not secure and not is_loopback_host(host):
        parser.error(f"a plain node is only allowed on 127.0.0.1 (got {host!r}); give --tls-cert and --tls-key")

    import slim_bindings as sb

    if not sb.is_initialized():
        sb.initialize_with_defaults()
    config = (
        sb.new_secure_server_config(args.listen, sb.TlsSource.FILE(cert=args.tls_cert, key=args.tls_key))
        if secure
        else sb.new_insecure_server_config(args.listen)
    )
    service = sb.create_service(args.name)
    service.run_server(config)
    done = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: done.set())
    print(f"slim node listening on {args.listen}", flush=True)
    try:
        done.wait()
    finally:
        service.stop_server(args.listen)
    return 0


if __name__ == "__main__":
    sys.exit(main())
