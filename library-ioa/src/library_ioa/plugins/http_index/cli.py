#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-http-index — build, serve, list, and pull a static artifact index."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mas.runtime.entrypoint import install_host_environment


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mas-http-index", description="Build and serve a static skill index.")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="Write index.json for a folder of skills")
    build.add_argument("dir", type=Path)
    serve = sub.add_parser("serve", help="Serve a folder (rebuilds index.json)")
    serve.add_argument("dir", type=Path)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    listing = sub.add_parser("list", help="List entries from a running index")
    listing.add_argument("--url", required=True)
    listing.add_argument("--kind", default="skill")
    listing.add_argument("--query", default="")
    listing.add_argument("--json", action="store_true")
    listing.add_argument("--local", action="store_true")
    pull = sub.add_parser("pull", help="Pull one entry into a folder")
    pull.add_argument("--url", required=True)
    pull.add_argument("name")
    pull.add_argument("--kind", default="skill")
    pull.add_argument("--dest", type=Path, default=Path("."))
    pull.add_argument("--local", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    install_host_environment()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "build":
        from library_ioa.plugins.http_index.index import write_index

        dest = write_index(args.dir)
        print(str(dest))
        return 0
    if args.command == "serve":
        from library_ioa.plugins.http_index.server import serve_directory, server_url

        server = serve_directory(args.dir, host=args.host, port=args.port)
        print(server_url(server), flush=True)
        try:
            server.thread.join()  # type: ignore[attr-defined]
        except KeyboardInterrupt:
            server.shutdown()
        return 0
    from mas.runtime.catalog.types import LibraryConfig, TrustPolicy

    from library_ioa.plugins.http_index.source import HttpIndexCatalogSource

    config = LibraryConfig(
        id="cli",
        protocol="http-index",
        url=args.url,
        trust=TrustPolicy(local=args.local, require_digest=False),
    )
    source = HttpIndexCatalogSource(config)
    if args.command == "list":
        page = source.list(args.kind, query=args.query or None)
        payload = [
            {"name": e.name, "kind": e.kind, "latest": e.latest, "description": e.description, "digest": e.digest}
            for e in page.entries
        ]
        print(json.dumps(payload, indent=2) if args.json else "\n".join(e.name for e in page.entries))
        return 0
    from mas.runtime.catalog.selector import Selector

    resolved = source.resolve(args.kind, args.name, Selector.latest())
    dest = args.dest / args.name
    dest.mkdir(parents=True, exist_ok=True)
    for item in resolved.files:
        data = source.fetch(resolved, item.path)
        target = dest / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    print(str(dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
