#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The three sandbox policy formats, on files written the way their own projects write them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.library.standard.plugins.sandbox.policy import NativePolicy, OciPolicy, SrtPolicy

# The complete example of the sandbox-runtime README: it asks for far more than a process sandbox here enforces.
SRT_README = {
    "network": {
        "allowedDomains": ["github.com", "*.github.com", "npmjs.org"],
        "deniedDomains": ["malicious.com"],
        "allowUnixSockets": ["/var/run/docker.sock"],
        "allowLocalBinding": False,
    },
    "filesystem": {
        "denyRead": ["~/.ssh"],
        "allowRead": [],
        "allowWrite": [".", "src/", "test/", "/tmp"],
        "denyWrite": [".env", "config/production.json"],
    },
    "ignoreViolations": {"*": ["/usr/bin"]},
    "enableWeakerNestedSandbox": False,
}


def write(tmp_path: Path, doc) -> Path:
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_the_readme_example_of_srt_is_refused_for_what_it_asks_beyond_the_sandbox(tmp_path) -> None:
    # kills: a policy that looks like a domain allow-list and an extra write area being run as a plain network cut
    policy = SrtPolicy().load(write(tmp_path, SRT_README))
    text = " | ".join(policy.unsupported)
    for named in ("allowedDomains", "allowUnixSockets", "allowWrite", "denyWrite", "ignoreViolations"):
        assert named in text, text
    assert "enableWeakerNestedSandbox" not in text  # turned off: nothing is asked
    assert policy.deny_read == ("~/.ssh",)


def test_an_srt_file_a_process_sandbox_can_keep_is_read_into_its_options(tmp_path) -> None:
    doc = {
        "network": {"allowedDomains": [], "deniedDomains": ["x.com"]},
        "filesystem": {"denyRead": ["~/.ssh", {"path": "./vault", "literal": True}], "allowWrite": ["."]},
    }
    policy = SrtPolicy().load(write(tmp_path, doc))
    assert not policy.unsupported
    assert policy.options() == {"deny_network": True, "deny_read": ["~/.ssh", "./vault"]}


def test_srt_without_a_network_key_means_no_network_like_srt_does(tmp_path) -> None:
    # kills: an absent allow-list read as an open network
    assert SrtPolicy().load(write(tmp_path, {})).deny_network is True


def test_an_oci_bundle_config_is_read_for_what_a_process_sandbox_keeps(tmp_path) -> None:
    doc = {
        "ociVersion": "1.2.0",
        "process": {"args": ["sh"], "rlimits": [{"type": "RLIMIT_AS", "soft": 2_000_000, "hard": 2_000_000}]},
        "root": {"path": "rootfs"},
        "linux": {
            "namespaces": [{"type": "pid"}, {"type": "network"}],
            "resources": {"memory": {"limit": 5_000_000}},
            "maskedPaths": ["/proc/kcore"],
        },
    }
    policy = OciPolicy().load(write(tmp_path, doc))
    assert policy.options() == {"deny_network": True, "deny_read": ["/proc/kcore"], "max_memory_bytes": 2_000_000}
    assert policy.unsupported == ("linux.namespaces pid",)


def test_oci_settings_no_process_sandbox_keeps_are_reported(tmp_path) -> None:
    doc = {
        "root": {"path": "rootfs", "readonly": True},
        "mounts": [{"destination": "/data", "type": "bind", "options": ["ro"]}],
        "process": {"noNewPrivileges": True, "rlimits": [{"type": "RLIMIT_NOFILE", "soft": 8, "hard": 8}]},
        "linux": {
            "seccomp": {"defaultAction": "SCMP_ACT_ERRNO"},
            "readonlyPaths": ["/proc/sys"],
            "namespaces": [{"type": "network", "path": "/var/run/netns/x"}],
        },
    }
    text = " | ".join(OciPolicy().load(write(tmp_path, doc)).unsupported)
    for named in ("root.readonly", "mounts", "noNewPrivileges", "RLIMIT_NOFILE", "seccomp", "readonlyPaths", "joining"):
        assert named in text, text


def test_an_oci_unlimited_memory_is_no_limit(tmp_path) -> None:
    doc = {"linux": {"resources": {"memory": {"limit": -1}}}}
    assert OciPolicy().load(write(tmp_path, doc)).max_memory_bytes is None


def test_the_native_file_takes_exactly_the_options_of_confined(tmp_path) -> None:
    doc = {"timeout_s": 2, "max_memory_bytes": 1 << 20, "deny_network": True, "deny_signals": True, "deny_read": ["/x"]}
    assert NativePolicy().load(write(tmp_path, doc)).options() == {**doc, "timeout_s": 2.0, "deny_read": ["/x"]}
    with pytest.raises(ValueError, match="unknown key"):
        NativePolicy().load(write(tmp_path, {"deny_netwrk": True}))


def test_yaml_files_are_read_too(tmp_path) -> None:
    path = tmp_path / "policy.yaml"
    path.write_text("deny_network: true\ntimeout_s: 3\n", encoding="utf-8")
    assert NativePolicy().load(path).options() == {"deny_network": True, "timeout_s": 3.0}


@pytest.mark.parametrize("fmt", [NativePolicy, SrtPolicy, OciPolicy])
def test_a_file_that_is_not_a_mapping_names_itself(fmt, tmp_path) -> None:
    path = tmp_path / "p.json"
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="p.json"):
        fmt().load(path)
