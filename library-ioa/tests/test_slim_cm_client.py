#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The Channel Manager backends: static startup config, and the slimctl subprocess."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import yaml
from library_ioa.plugins.slim.cm_client import SlimctlChannelManager, assert_cm_endpoint_allowed
from library_ioa.plugins.slim.cm_config import StaticChannelManager, channel_manager_config
from mas.library.standard.lib.comm.group_control import reconcile
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

GROUPS = {"reviewers": ["critic", "verifier"], "worker": ["worker-1", "worker-2"]}


def test_static_config_declares_the_groups_as_unowned_channels() -> None:
    text = channel_manager_config(GROUPS, identity="acme/lab/mas", secret_file="/run/slim.secret")
    cm = yaml.safe_load(text)["channel-manager"]
    assert cm["local-name"] == "acme/lab/channel-manager"
    assert cm["auth"] == {"type": "shared_secret", "secret": "${file:/run/slim.secret}"}
    assert cm["channels"] == [
        {
            "name": "acme/lab/reviewers",
            "participants": ["acme/lab/mas.critic", "acme/lab/mas.verifier"],
            "mls-enabled": True,
        },
        {
            "name": "acme/lab/worker",
            "participants": ["acme/lab/mas.worker-1", "acme/lab/mas.worker-2"],
            "mls-enabled": True,
        },
    ]
    assert text == channel_manager_config(GROUPS, identity="acme/lab/mas", secret_file="/run/slim.secret")
    assert "owner" not in text and "grant" not in text


def test_static_config_refuses_a_plaintext_api_off_loopback_and_a_bad_identity() -> None:
    with pytest.raises(AgentCommError, match="127.0.0.1"):
        channel_manager_config(GROUPS, identity="acme/lab/mas", secret_file="s", api="10.0.0.1:10356")
    with pytest.raises(AgentCommError, match="org/ns/service"):
        channel_manager_config(GROUPS, identity="acme/lab", secret_file="s")


def test_static_manager_is_a_group_control() -> None:
    manager = StaticChannelManager("acme/lab", "acme/lab/mas", mls=False)
    reconcile(manager, GROUPS)
    assert manager.channels() == ["reviewers", "worker"]
    assert not reconcile(manager, GROUPS)
    assert yaml.safe_load(yaml.safe_dump(manager.config()))["channel-manager"]["channels"][0]["mls-enabled"] is False


def test_unauthenticated_cm_rejected_off_loopback() -> None:
    with pytest.raises(AgentCommError, match="127.0.0.1"):
        assert_cm_endpoint_allowed("10.0.0.1:10356")
    assert_cm_endpoint_allowed("127.0.0.1:10356")
    assert_cm_endpoint_allowed("[::1]:10356")
    assert_cm_endpoint_allowed("10.0.0.1:10356", tls=True)
    with pytest.raises(AgentCommError, match="127.0.0.1"):
        SlimctlChannelManager("acme/lab", "acme/lab/mas", endpoint="10.0.0.1:10356")
    SlimctlChannelManager("acme/lab", "acme/lab/mas", endpoint="10.0.0.1:10356", ca_file="ca.pem")


def test_static_config_refuses_what_the_manager_refuses() -> None:
    with pytest.raises(AgentCommError, match="no participants"):
        channel_manager_config({"empty": []}, identity="acme/lab/mas", secret_file="s")
    with pytest.raises(AgentCommError, match="one SLIM name component"):
        channel_manager_config({"a/b": ["x"]}, identity="acme/lab/mas", secret_file="s")


_SUBCOMMANDS = {
    "list-channels",
    "list-participants",
    "create-channel",
    "delete-channel",
    "add-participant",
    "delete-participant",
}


class _Slimctl:
    """slimctl on a Channel Manager that holds ``channels`` and applies each change; records every command.

    A command whose subcommand and arguments equal ``fail`` exits 1 once, as a change refused part way would.
    """

    def __init__(self, monkeypatch, channels: dict[str, list[str]], code: int = 0, err: str = "") -> None:
        self.cmds: list[list[str]] = []
        self.channels = channels
        self.code, self.err = code, err
        self.fail: tuple[str, ...] = ()
        monkeypatch.setattr("library_ioa.plugins.slim.cm_client.shutil.which", lambda _n: "/bin/slimctl")
        monkeypatch.setattr("library_ioa.plugins.slim.cm_client.subprocess.run", self.run)

    def run(self, cmd, **_kwargs):
        at = next(i for i, arg in enumerate(cmd) if arg in _SUBCOMMANDS)
        self.cmds.append(list(cmd[at:]))
        self.globals = list(cmd[:at])
        sub, *args = cmd[at : at + 3]
        if self.fail == (sub, *args):
            self.fail = ()
            return SimpleNamespace(returncode=1, stdout="", stderr="participant not reachable")
        out = ""
        if sub == "list-channels":
            out = f"Channels ({len(self.channels)}):\n" + "".join(
                f"  - {n} (owner: did:key:z6Mk)\n" for n in self.channels
            )
        elif sub == "list-participants":
            out = "Participants:\n" + "".join(
                f"  - {p}\n" for p in ["acme/lab/channel-manager", *self.channels[args[0]]]
            )
        elif self.code == 0 and sub == "create-channel":
            self.channels[args[0]] = []
        elif self.code == 0 and sub == "delete-channel":
            self.channels.pop(args[0])
        elif self.code == 0 and sub == "add-participant":
            self.channels[args[0]].append(args[1])
        elif self.code == 0 and sub == "delete-participant":
            self.channels[args[0]].remove(args[1])
        return SimpleNamespace(returncode=self.code, stdout=out, stderr=self.err)


def _client(**kw) -> SlimctlChannelManager:
    return SlimctlChannelManager(
        "acme/lab", "acme/lab/mas", key_file="admin.pem", audience="acme/lab/channel-manager", **kw
    )


def test_slimctl_reconciles_through_its_real_subcommands(monkeypatch) -> None:
    fake = _Slimctl(
        monkeypatch, {"acme/lab/old": ["acme/lab/mas.x"], "acme/lab/team": ["acme/lab/mas.a", "acme/lab/mas.b"]}
    )
    done = reconcile(_client(), {"team": ["a", "c"], "new": ["a"]})
    assert (done.created, done.invited, done.removed, done.closed) == (
        ["new"],
        [("team", "c")],
        [("team", "b")],
        ["old"],
    )
    sent = [c for c in fake.cmds if c[0] not in ("list-channels", "list-participants")]
    assert sent == [
        ["add-participant", "acme/lab/team", "acme/lab/mas.c", "--key", "admin.pem"],
        ["delete-participant", "acme/lab/team", "acme/lab/mas.b", "--key", "admin.pem"],
        ["create-channel", "acme/lab/new", "--key", "admin.pem", "--audience", "acme/lab/channel-manager"],
        ["add-participant", "acme/lab/new", "acme/lab/mas.a", "--key", "admin.pem"],
        ["delete-channel", "acme/lab/old", "--key", "admin.pem", "--audience", "acme/lab/channel-manager"],
    ]
    assert fake.channels == {"acme/lab/team": ["acme/lab/mas.a", "acme/lab/mas.c"], "acme/lab/new": ["acme/lab/mas.a"]}
    assert fake.globals == ["/bin/slimctl", "channel-manager", "--server", "127.0.0.1:10356", "--timeout", "15s"]


def test_a_rerun_finishes_a_half_applied_run(monkeypatch) -> None:
    fake = _Slimctl(monkeypatch, {})
    fake.fail = ("add-participant", "acme/lab/team", "acme/lab/mas.b")
    with pytest.raises(AgentCommError, match="not reachable"):
        reconcile(_client(), {"team": ["a", "b"]})
    assert fake.channels == {"acme/lab/team": ["acme/lab/mas.a"]}
    done = reconcile(_client(), {"team": ["a", "b"]})
    assert (done.created, done.invited) == ([], [("team", "b")])
    assert fake.channels == {"acme/lab/team": ["acme/lab/mas.a", "acme/lab/mas.b"]}
    assert not reconcile(_client(), {"team": ["a", "b"]})


def test_slimctl_errors_and_missing_key_are_clear(monkeypatch) -> None:
    with pytest.raises(AgentCommError, match="not found"):
        SlimctlChannelManager("acme/lab", "acme/lab/mas", binary="slimctl-not-installed-xyz").channels()
    _Slimctl(monkeypatch, {}, code=1, err="denied")
    with pytest.raises(AgentCommError, match="denied"):
        _client().close_channel("team")
    with pytest.raises(AgentCommError, match="key_file"):
        SlimctlChannelManager("acme/lab", "acme/lab/mas").invite("team", "a")
