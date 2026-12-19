#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``slim-channels``: a lifecycle hook that makes the SLIM channel manager know the agents a run exposes.

It wraps ``slimctl channel-manager`` (argv array, no shell, a minimal environment, a timeout). When an agent opens, the
hook makes sure the group channel exists and the agent is a participant; when it closes, it removes the participant and
deletes the channel once nobody is left. Every step reads first (``list-channels``, ``list-participants``), so a repeat
is a no-op. Routes and connections have no ``slimctl`` command that adds or removes them in the documentation this was
written from (only ``list``), so the hook does not touch them.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, ClassVar

from library_ioa.plugins.slim.names import slim_app_triple

if TYPE_CHECKING:
    from mas.ctl.hooks import HookContext, RunBinding

AGENT_OPENED, AGENT_CLOSED = "agent.opened", "agent.closed"  # the names mas.ctl.hooks defines; the
RUN_STARTED, RUN_ENDED = "run.started", "run.ended"  # agent image never imports mas-ctl

MAX_OUTPUT = 64 * 1024
DEFAULT_TIMEOUT_S = 15.0
MAX_TIMEOUT_S = 120.0
_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR")
_NAME = re.compile(r"^[\w.\-]+/[\w.\-]+/[\w.\-]+$")  # org/namespace/app
_NAME_IN_TEXT = re.compile(r"[\w.\-]+/[\w.\-]+/[\w.\-]+")
_CHANNEL_LINE = re.compile(r"^\s*-\s+(\S+)", re.MULTILINE)
_TLS_FLAGS = (("ca_file", "--tls.ca_file"), ("cert_file", "--tls.cert_file"), ("key_file", "--tls.key_file"))


class SlimCtlError(RuntimeError):
    """``slimctl`` could not run, timed out or exited non-zero. The text is the subcommand and the exit code only."""


class SlimChannelsHook:
    kind: ClassVar[str] = "lifecycle_hook"
    blocking: ClassVar[bool] = True  # the channel must exist before the agent is reached; a row may say `false`
    events: ClassVar[frozenset[str]] = frozenset({AGENT_OPENED, AGENT_CLOSED, RUN_STARTED, RUN_ENDED})
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["server", "owner_key", "audience"],
        # `true` stands in for slimctl (it prints nothing and exits 0): the wiring runs, no channel manager is called
        "examples": [
            {
                "server": "127.0.0.1:46358",
                "owner_key": {"secret": "slim-owner-key"},
                "audience": "acme/lab/channel-manager",
                "channel": "acme/lab/kit",
                "participants": ["acme/lab/kit-agent"],
                "slimctl": "true",
            }
        ],
        "properties": {
            "server": {"type": "string", "minLength": 1, "description": "Channel manager gRPC endpoint, host:port."},
            "owner_key": {"x-secret": True, "description": "Secret ref: the owner's Ed25519 key, PKCS#8 PEM."},
            "audience": {"type": "string", "minLength": 1, "description": "SLIM name of the channel manager."},
            "channel": {"type": "string", "description": "org/namespace/channel. Default: derived from the MAS."},
            "participants": {
                "type": "array",
                "items": {"type": "string"},
                "description": "org/namespace/app names. Replaces the derived list (run.started, run.ended).",
            },
            "slimctl": {"type": "string", "default": "slimctl", "description": "The binary, a name on PATH or a path."},
            "config": {
                "type": "string",
                "description": "A slimctl config file (basic auth lives there, never in argv).",
            },
            "tls": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "ca_file": {"type": "string"},
                    "cert_file": {"type": "string"},
                    "key_file": {"type": "string"},
                    "insecure_skip_verify": {"type": "boolean"},
                },
            },
            "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_TIMEOUT_S},
        },
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()

    # -- what the hook derives ------------------------------------------------------------------------------------

    @staticmethod
    def _participant(address: str) -> str:
        return "/".join(slim_app_triple(address))

    def _plan(self, run: RunBinding, params: Mapping[str, Any]) -> tuple[str, list[str]] | None:
        """The channel and the participants this MAS needs, or None when it needs no group."""
        listed = [str(p) for p in params.get("participants") or ()]
        triples = [self._participant(b.address) for b in run.agents if b.address]
        members = listed or triples
        channel = str(params.get("channel") or "")
        if not channel:
            if len(triples) < 2:
                return None
            slug = re.sub(r"[^a-z0-9_-]+", "-", run.name.lower()).strip("-") or "mas"
            channel = "/".join([*triples[0].split("/")[:2], slug])
        return channel, members

    def check(self, run: RunBinding, params: Mapping[str, Any]) -> list[str]:
        problems = [
            f"participant {p!r} is not org/namespace/app"
            for p in params.get("participants") or ()
            if not _NAME.match(str(p))
        ]
        if params.get("channel") and not _NAME.match(str(params["channel"])):
            problems.append(f"channel {params['channel']!r} is not org/namespace/channel")
        if not params.get("participants"):
            problems += [
                f"agent {b.agent_id!r} has no SLIM address (the bottom layer of its chain is not slim)"
                for b in run.agents
                if not b.address
            ]
        return problems

    # -- events -----------------------------------------------------------------------------------------------------

    def on(self, event: str, ctx: HookContext) -> None:
        explicit = bool(ctx.params.get("participants"))
        if explicit != event.startswith("run."):
            return  # an explicit list is handled per run, a derived one per exposure
        plan = self._plan(ctx.run, ctx.params)
        if plan is None:
            return
        channel, members = plan
        if not explicit:
            if ctx.binding is None or not ctx.binding.address:
                return
            members = [self._participant(ctx.binding.address)]
        with self._lock, _Ctl(ctx) as ctl:
            if event in (AGENT_OPENED, RUN_STARTED):
                self._ensure(ctl, channel, members)
            else:
                self._remove(ctl, channel, members)

    @staticmethod
    def _ensure(ctl: _Ctl, channel: str, members: list[str]) -> None:
        if channel not in ctl.channels():
            ctl.run("create-channel", channel, *ctl.sign(audience=True))
        present = ctl.participants(channel)
        for member in members:
            if member not in present:
                ctl.run("add-participant", channel, member, *ctl.sign())

    @staticmethod
    def _remove(ctl: _Ctl, channel: str, members: list[str]) -> None:
        if channel not in ctl.channels():
            return
        present = ctl.participants(channel)
        for member in members:
            if member in present:
                ctl.run("delete-participant", channel, member, *ctl.sign())
        if not ctl.participants(channel):
            ctl.run("delete-channel", channel, *ctl.sign(audience=True))


class _Ctl:
    """One ``slimctl channel-manager`` session of a hook call: the owner key lives in a private file until it ends."""

    def __init__(self, ctx: HookContext) -> None:
        self._p = ctx.params
        self._ctx = ctx
        self._env = {k: v for k, v in ctx.host_env.items() if k in _ENV_KEYS}
        self._pem = ""
        self._dir: str | None = None
        self._key = ""

    def __enter__(self) -> _Ctl:
        self._pem = self._ctx.reveal(self._p["owner_key"])
        self._dir = tempfile.mkdtemp(prefix="slim-channels-")  # mode 0700
        self._key = os.path.join(self._dir, "owner.pem")
        fd = os.open(self._key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(self._pem)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._dir:
            shutil.rmtree(self._dir, ignore_errors=True)

    def sign(self, *, audience: bool = False) -> list[str]:
        return ["--key", self._key, *(["--audience", str(self._p["audience"])] if audience else [])]

    def _argv(self, binary: str, sub: tuple[str, ...]) -> list[str]:
        argv = [binary, "channel-manager", "--server", str(self._p["server"])]
        if self._p.get("config"):
            argv += ["--config", str(self._p["config"])]
        tls = self._p.get("tls") or {}
        for key, flag in _TLS_FLAGS:
            if tls.get(key):
                argv += [flag, str(tls[key])]
        if tls.get("insecure_skip_verify"):
            argv += ["--tls.insecure_skip_verify"]
        timeout = self.timeout
        return [*argv, "--timeout", f"{timeout:g}s", *sub]

    @property
    def timeout(self) -> float:
        return min(float(self._p.get("timeout_s") or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S)

    def run(self, *sub: str) -> str:
        binary = shutil.which(str(self._p.get("slimctl") or "slimctl"), path=self._env.get("PATH") or os.defpath)
        if binary is None:
            raise SlimCtlError("slimctl is not installed")
        try:
            done = subprocess.run(  # argv array, never a shell
                self._argv(binary, sub),
                env=self._env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self.timeout + 5,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise SlimCtlError(f"slimctl {sub[0]} timed out") from None
        except OSError as exc:
            raise SlimCtlError(f"slimctl {sub[0]} could not start ({type(exc).__name__})") from None
        if done.returncode != 0:
            detail = done.stderr[:200].decode("utf-8", "replace").replace(self._pem, "***") if self._pem else ""
            self._ctx.log.warning("slimctl %s exited %d: %s", sub[0], done.returncode, detail.strip())
            raise SlimCtlError(f"slimctl {sub[0]} exited {done.returncode}")
        return done.stdout[:MAX_OUTPUT].decode("utf-8", "replace")

    def channels(self) -> set[str]:
        return set(_CHANNEL_LINE.findall(self.run("list-channels")))

    def participants(self, channel: str) -> set[str]:
        return set(_NAME_IN_TEXT.findall(self.run("list-participants", channel))) - {channel}
