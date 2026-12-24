#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-github — list, resolve, and pull a directory of skills from a GitHub repo."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mas.runtime.entrypoint import install_host_environment


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mas-github",
        description="List and pull skills from a GitHub repository.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("list", "List skill folders"),
        ("resolve", "Resolve one skill"),
        ("pull", "Pull a skill tree"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--url", required=True, help="https://github.com/owner/repo")
        cmd.add_argument("--api-url", default="", help="API root (tests, GitHub Enterprise)")
        cmd.add_argument("--path", default="", help="Subdirectory of skills")
        cmd.add_argument("--ref", default="main")
        cmd.add_argument("--json", action="store_true")
        cmd.add_argument("--local", action="store_true", help="Allow loopback API hosts")
        if name != "list":
            cmd.add_argument("name")
            cmd.add_argument("--selector", default="latest")
        if name == "pull":
            cmd.add_argument("--dest", type=Path, default=Path("."))
    return parser


def _client(args: argparse.Namespace):
    from library_ioa.plugins.github.client import GitHubClient

    return GitHubClient(
        url=args.url,
        api_url=args.api_url,
        ref=args.ref,
        path=args.path,
        local=args.local,
    )


def main(argv: list[str] | None = None) -> int:
    install_host_environment()
    parser = _build_parser()
    args = parser.parse_args(argv)
    client = _client(args)
    if args.command == "list":
        names = client.list_skill_dirs()
        if args.json:
            print(json.dumps(names))
        else:
            print("\n".join(names))
        return 0
    if args.command == "resolve":
        files = client.skill_files(args.name, ref=args.ref)
        payload = {"name": args.name, "files": files}
        print(json.dumps(payload, indent=2) if args.json else payload)
        return 0
    dest = args.dest / args.name
    dest.mkdir(parents=True, exist_ok=True)
    for item in client.skill_files(args.name, ref=args.ref):
        folder = client.folder_for(args.name, client.git_tree(args.ref))
        repo_path = f"{folder}/{item['path']}" if folder else item["path"]
        data = client.file_bytes(repo_path, ref=args.ref)
        target = dest / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    print(str(dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
