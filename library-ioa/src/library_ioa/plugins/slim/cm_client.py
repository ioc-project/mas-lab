#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Channel Manager through the ``slimctl channel-manager`` subprocess, as a :class:`GroupControl`.

``slimctl`` signs every change with the Ed25519 key it is given and never acts on its own authority, so a
change needs ``key_file`` (and ``audience`` for create and delete): it creates owned channels, and MAS Lab
holds no key material. Listing signs nothing. Arguments are always an array, never a shell string, and every
call is bounded by ``timeout_s``.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.secrets import child_env

from library_ioa.plugins.slim.names import agent_of, participant_name

DEFAULT_API = "127.0.0.1:10356"
_LOCAL = {"127.0.0.1", "localhost", "::1"}


def assert_cm_endpoint_allowed(endpoint: str, *, tls: bool = False) -> None:
    host = endpoint.rsplit(":", 1)[0].strip().strip("[]").lower()
    if host not in _LOCAL and not tls:
        raise AgentCommError("a plaintext Channel Manager API is only allowed on 127.0.0.1")


class SlimctlChannelManager:
    """The Channel Manager's groups, driven by ``slimctl channel-manager``."""

    def __init__(
        self,
        namespace: str,
        service: str,
        *,
        endpoint: str = DEFAULT_API,
        binary: str = "slimctl",
        key_file: str = "",
        audience: str = "",
        mls: bool = True,
        ca_file: str = "",
        timeout_s: float = 15.0,
    ) -> None:
        assert_cm_endpoint_allowed(endpoint, tls=bool(ca_file))
        self.namespace = namespace
        self.service = service
        self.endpoint = endpoint
        self.binary = binary
        self.key_file = key_file
        self.audience = audience
        self.mls = bool(mls)
        self.timeout_s = float(timeout_s)
        # The manager is in every roster (it moderates the group); its name is the audience unless configured.
        self.local_name = audience or f"{namespace}/channel-manager"
        self._tls = ["--tls.ca_file", ca_file] if ca_file else []

    def _run(self, args: list[str]) -> str:
        exe = shutil.which(self.binary)
        if exe is None:
            raise AgentCommError(f"{self.binary} not found; install slimctl")
        cmd = [exe, "channel-manager", "--server", self.endpoint, "--timeout", f"{self.timeout_s:g}s", *self._tls]
        try:
            proc = subprocess.run(
                [*cmd, *args],
                env=child_env(),
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout_s + 5,
            )
        except subprocess.TimeoutExpired:
            raise AgentCommError(f"slimctl {args[0]} timed out") from None
        except OSError as exc:
            raise AgentCommError(f"cannot run {self.binary}: {exc.strerror or 'failed'}") from None
        if proc.returncode != 0:
            raise AgentCommError(proc.stderr.strip() or proc.stdout.strip() or "slimctl failed")
        return proc.stdout

    def _signed(self, args: list[str], *, audience: bool = False) -> None:
        if not self.key_file:
            raise AgentCommError("slimctl signs every change: give key_file (an Ed25519 key)")
        args = [*args, "--key", self.key_file]
        if audience:
            if not self.audience:
                raise AgentCommError("create and delete of a channel name the manager: give audience")
            args += ["--audience", self.audience]
        self._run(args)

    def _channel(self, name: str) -> str:
        return name if name.startswith(f"{self.namespace}/") else f"{self.namespace}/{name}"

    @staticmethod
    def _listed(output: str) -> list[str]:
        """Names on the ``  - <name> ...`` lines of a list command."""
        return [line.strip()[2:].split()[0] for line in output.splitlines() if line.strip().startswith("- ")]

    def create_channel(self, name: str, members: list[str], options: dict[str, Any] | None = None) -> str:
        if options:
            raise AgentCommError("create_channel options are not supported")
        args = ["create-channel", self._channel(name)]
        self._signed(args if self.mls else [*args, "--disable-mls"], audience=True)
        for member in members:
            self.invite(name, member)
        return name

    def invite(self, channel: str, member: str) -> None:
        self._signed(["add-participant", self._channel(channel), participant_name(self.service, member)])

    def remove(self, channel: str, member: str) -> None:
        self._signed(["delete-participant", self._channel(channel), participant_name(self.service, member)])

    def close_channel(self, channel: str) -> None:
        self._signed(["delete-channel", self._channel(channel)], audience=True)

    def members(self, channel: str) -> list[str]:
        listed = self._listed(self._run(["list-participants", self._channel(channel)]))
        return sorted(agent_of(p) for p in listed if p != self.local_name)

    def channels(self) -> list[str]:
        prefix = f"{self.namespace}/"
        return sorted(n[len(prefix) :] for n in self._listed(self._run(["list-channels"])) if n.startswith(prefix))
