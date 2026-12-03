#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-slim``: join a SLIM node by hand, with no model and no MAS.

    printf %s "$SLIM_SECRET" | mas-slim listen --identity acme/lab/desk --agent billing
    printf %s "$SLIM_SECRET" | mas-slim send --identity acme/lab/desk --as triage billing "I was charged twice"

``listen`` links one agent and answers every request. ``send`` links as an
agent, sends one request, and prints the reply. Each command runs a
one-layer stack (``slim``), the same stack a Flavour binds to a ``slim``
infra row. Both read the shared secret from standard input (``--secret-file -``,
the default) or from a file. Neither reads the environment.

``group-config`` prints the Channel Manager startup config for the declared groups; ``group-sync`` brings a
running Channel Manager to them through ``slimctl``. A rerun of ``group-sync`` finishes a half-applied one.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from mas.library.standard.lib.comm.group_control import reconcile
from mas.library.standard.lib.stack import StackError, StackHandle
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.entrypoint import install_host_environment
from mas.runtime.spec.yaml_errors import YamlLoadError, safe_yaml_load

from library_ioa.plugins.slim.cm_client import DEFAULT_API, SlimctlChannelManager
from library_ioa.plugins.slim.cm_config import DEFAULT_NODE, channel_manager_config


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--identity", required=True, help="org/ns/service, as on the slim infra row")
    common.add_argument("--url", default="http://127.0.0.1:46357", help="the SLIM node")
    common.add_argument(
        "--secret-file", default="-", help="file holding the shared secret; '-' (the default) reads standard input"
    )
    common.add_argument("--timeout", type=float, default=3.0, help="seconds to wait for the node and for replies")

    parser = argparse.ArgumentParser(prog="mas-slim", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    listen = sub.add_parser("listen", parents=[common], help="link an agent and answer its requests")
    listen.add_argument("--agent", required=True, help="agent id to join as")
    listen.add_argument("--reply", default="", help="fixed reply (default: 'ack: <request>')")
    send = sub.add_parser("send", parents=[common], help="send one request and print the reply")
    send.add_argument("--as", dest="sender", required=True, help="agent id to join as")
    send.add_argument("target", help="an agent id, or the identity for anycast")
    send.add_argument("task", help="the request text")
    groups = argparse.ArgumentParser(add_help=False)
    groups.add_argument("--identity", required=True, help="org/ns/service, as on the slim infra row")
    groups.add_argument(
        "--groups",
        default="-",
        help="YAML of group name to members, or a MAS spec (its spec.agency.groups); '-' is stdin",
    )
    groups.add_argument("--no-mls", action="store_true", help="create the channels without MLS")
    config = sub.add_parser(
        "group-config", parents=[groups], help="write the Channel Manager startup config for declared groups"
    )
    config.add_argument(
        "--secret-file",
        required=True,
        help="file with the node's shared secret, no trailing newline; only its path is written",
    )
    config.add_argument("--node", default=DEFAULT_NODE, help="the SLIM node URL")
    config.add_argument("--api", default=DEFAULT_API, help="where the manager serves its API")
    sync = sub.add_parser(
        "group-sync", parents=[groups], help="bring a running Channel Manager to the declared groups (slimctl)"
    )
    sync.add_argument("--server", default=DEFAULT_API, help="the Channel Manager API")
    sync.add_argument("--key", default="", help="the Ed25519 key slimctl signs changes with (PKCS#8 PEM file)")
    sync.add_argument("--audience", default="", help="the Channel Manager's audience (its local-name by default)")
    sync.add_argument("--slimctl", default="slimctl", help="the slimctl binary")
    sync.add_argument("--ca-file", default="", help="CA of a TLS Channel Manager API")
    sync.add_argument("--prune", action="store_true", help="also delete channels of the namespace not declared")
    return parser


def _secret(path: str, stdin: TextIO) -> str:
    try:
        text = stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        raise AgentCommError(f"cannot read the secret: {exc.strerror or exc}") from None
    secret = text.strip()
    if not secret:
        raise AgentCommError("no secret on --secret-file (the shared secret, at least 32 bytes)")
    return secret


def _stack(args: argparse.Namespace, answer: Callable[..., str], stdin: TextIO) -> StackHandle:
    params = {
        "url": args.url,
        "identity": args.identity,
        "secret": _secret(args.secret_file, stdin),
        "timeout_s": args.timeout,
        "reply_timeout_s": args.timeout,  # --timeout also bounds the wait for a reply
    }
    return StackHandle("mas-slim", [{"type": "slim", "params": params}], answer)


def main(argv: Sequence[str] | None = None, *, stop: threading.Event | None = None, stdin: TextIO | None = None) -> int:
    install_host_environment()
    args = _parser().parse_args(argv)
    source = stdin if stdin is not None else sys.stdin
    try:
        if args.command == "group-config":
            return _group_config(args, source)
        if args.command == "group-sync":
            return _group_sync(args, source)
        if args.command == "listen":
            return _listen(args, stop or threading.Event(), source)
        return _send(args, source)
    except (AgentCommError, StackError) as exc:
        print(f"mas-slim: {exc}", file=sys.stderr)
        return 1


def _groups(path: str, stdin: TextIO) -> dict[str, list[str]]:
    try:
        text = stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8")
        groups = safe_yaml_load(text, source="the groups")
    except OSError as exc:
        raise AgentCommError(f"cannot read the groups: {exc.strerror or 'failed'}") from None
    except YamlLoadError:
        raise AgentCommError("the groups are not valid YAML") from None
    if isinstance(groups, dict) and isinstance(groups.get("spec"), dict):
        groups = (groups["spec"].get("agency") or {}).get("groups") or {}
    if not isinstance(groups, dict) or not all(isinstance(m, list) for m in groups.values()):
        raise AgentCommError("the groups are a mapping of a group name to a list of members")
    return {str(name): [str(m) for m in members] for name, members in groups.items()}


def _namespace(identity: str) -> str:
    parts = [p for p in identity.split("/") if p]
    if len(parts) != 3:
        raise AgentCommError(f"identity {identity!r} must be org/ns/service")
    return "/".join(parts[:2])


def _group_config(args: argparse.Namespace, stdin: TextIO) -> int:
    print(
        channel_manager_config(
            _groups(args.groups, stdin),
            identity=args.identity,
            secret_file=args.secret_file,
            mls=not args.no_mls,
            node=args.node,
            api=args.api,
        ),
        end="",
    )
    return 0


def _group_sync(args: argparse.Namespace, stdin: TextIO) -> int:
    manager = SlimctlChannelManager(
        _namespace(args.identity),
        args.identity,
        endpoint=args.server,
        binary=args.slimctl,
        key_file=args.key,
        audience=args.audience,
        mls=not args.no_mls,
        ca_file=args.ca_file,
    )
    done = reconcile(manager, _groups(args.groups, stdin), prune=args.prune)
    for name in done.created:
        print(f"created {name}")
    for verb, pairs in (("invited", done.invited), ("removed", done.removed)):
        for name, member in pairs:
            print(f"{verb} {member} in {name}")
    for name in done.closed:
        print(f"deleted {name}")
    return 0


def _listen(args: argparse.Namespace, stop: threading.Event, stdin: TextIO) -> int:
    def answer(agent_id: str, task: str, *_rest: object) -> str:
        print(f"[{agent_id}] {task}", flush=True)
        return args.reply or f"ack: {task}"

    stack = _stack(args, answer, stdin)
    try:
        stack.link(args.agent)
        print(f"{args.agent} is listening as {stack.agent_name(args.agent)}", flush=True)
        try:
            stop.wait()
        except KeyboardInterrupt:
            pass
    finally:
        stack.close()
    return 0


def _send(args: argparse.Namespace, stdin: TextIO) -> int:
    stack = _stack(args, lambda *_: "", stdin)
    try:
        sender = stack.link(args.sender)
        print(asyncio.run(sender.asend(args.target, args.task)))
    finally:
        stack.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
