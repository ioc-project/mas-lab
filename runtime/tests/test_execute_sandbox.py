#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import os
from pathlib import Path

from mas.library.standard.plugins.sandbox.workdir import WorkdirSandbox
from mas.runtime.contracts.sandbox import sandbox_from_name
from mas.runtime.driver.executors.tool import aexecute_engine_tool


class _CwdTool:
    def claims(self, tool_name: str, *, ctx=None) -> bool:
        return tool_name == "cwd"

    def call(self, tool_name: str, arguments: dict, **_: object) -> str:
        marker = Path("sandbox-marker.txt")
        marker.write_text("inside")
        return os.getcwd()


async def test_workdir_sandbox_is_the_body_of_allow(tmp_path: Path) -> None:
    root = tmp_path / "jail"
    host = Path.cwd()
    out = await aexecute_engine_tool(
        "cwd",
        engine_contracts=(_CwdTool(),),
        sandbox=WorkdirSandbox(root),
    )
    assert Path(out) == root.resolve()
    assert (root / "sandbox-marker.txt").read_text() == "inside"
    assert not (host / "sandbox-marker.txt").exists()
    assert Path.cwd() == host


async def test_remote_style_tool_provider_still_runs_inside_sandbox() -> None:
    """REMOTE (and any tool_provider) must hit execute_engine_tool, hence the sandbox."""

    class _RemoteProvider:
        def call_tool(self, name, arguments, **_kw):
            return {"ok": True, "tool": name, "args": arguments}

    class _RecordingBox:
        def __init__(self) -> None:
            self.seen: str | None = None

        def run(self, body, *, tool_name=""):
            self.seen = tool_name
            return body()

        async def arun(self, body, *, tool_name=""):
            self.seen = tool_name
            return await body()

    box = _RecordingBox()
    out = await aexecute_engine_tool(
        "remote_echo",
        arguments={"text": "hi"},
        tool_provider=_RemoteProvider(),
        sandbox=box,
    )
    assert box.seen == "remote_echo"
    assert "remote_echo" in out


def test_sandbox_from_name_passthrough() -> None:
    box = sandbox_from_name("none")
    assert box.run(lambda: 7) == 7


def test_a_sandbox_row_selects_the_sandbox(tmp_path: Path) -> None:
    from mas.runtime.contracts.sandbox import PassthroughSandbox, sandbox_from_row

    assert isinstance(sandbox_from_row({"plugin": "none"}), PassthroughSandbox)
    box = sandbox_from_row({"plugin": "workdir"}, base_dir=tmp_path)
    assert isinstance(box, WorkdirSandbox) and box.root == (tmp_path / "sandbox").resolve()
    box = sandbox_from_row({"plugin": "workdir", "root": "jail"}, base_dir=tmp_path)
    assert box.root == (tmp_path / "jail").resolve()
    assert box.confines_writes is False  # the workdir sandbox says so


def test_a_sandbox_row_refuses_what_it_cannot_apply(tmp_path: Path) -> None:
    import pytest
    from mas.runtime.contracts.sandbox import parse_sandbox_row, sandbox_from_row

    with pytest.raises(ValueError, match="unknown plugin 'bubblewrap'"):
        sandbox_from_row({"plugin": "bubblewrap"}, base_dir=tmp_path)
    bad_rows = [
        3,
        "workdir",
        {"root": "x"},
        {"plugin": "workdir", "typo": 1},
        {"plugin": "workdir", "root": ""},
        {"plugin": ""},
        {"plugin": "workdir", "params": ["x"]},
        {"plugin": "workdir", "policy": {"type": "srt"}},
        {"plugin": "workdir", "policy": {"type": "srt", "ref": ""}},
    ]
    for bad in bad_rows:
        with pytest.raises(ValueError, match="sandbox"):
            parse_sandbox_row(bad)
    with pytest.raises(ValueError, match="does not take"):
        sandbox_from_row({"plugin": "workdir", "params": {"nope": 1}}, base_dir=tmp_path)
    with pytest.raises(ValueError, match="takes no policy"):
        sandbox_from_row({"plugin": "none", "params": {"deny_network": True}})


def test_a_relative_deny_read_starts_at_the_manifest_like_the_root(tmp_path, monkeypatch) -> None:
    # kills: deny_read read from the working directory while root is read from the manifest's folder
    from mas.runtime.contracts.sandbox import sandbox_from_row

    (tmp_path / "manifest").mkdir()
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    box = sandbox_from_row(
        {"plugin": "confined", "root": "box", "params": {"deny_read": ["vault"]}}, base_dir=tmp_path / "manifest"
    )
    assert box.denied_reads == (str(tmp_path / "manifest" / "vault"),)
    assert box.root == (tmp_path / "manifest" / "box").resolve()


def test_a_policy_file_sets_the_options_of_the_sandbox(tmp_path) -> None:
    # kills: a policy file pointed at by a row that does not reach the sandbox
    from mas.runtime.contracts.sandbox import sandbox_from_row

    (tmp_path / "p.json").write_text('{"network": {"allowedDomains": []}, "filesystem": {"denyRead": ["vault"]}}')
    row = {"plugin": "confined", "policy": {"type": "srt", "ref": "p.json"}}
    box = sandbox_from_row(row, base_dir=tmp_path)
    assert box.confines_network is True and box.confines_reads is True
    assert box.denied_reads == (str(tmp_path / "vault"),)


def test_a_policy_that_asks_for_more_than_the_sandbox_enforces_is_refused(tmp_path) -> None:
    # kills: a domain allow-list read as "network allowed" and the body running with less than the file says
    import pytest
    from mas.runtime.contracts.sandbox import sandbox_from_row

    (tmp_path / "p.json").write_text('{"network": {"allowedDomains": ["github.com"]}}')
    with pytest.raises(ValueError, match="cannot enforce.*allowedDomains"):
        sandbox_from_row({"plugin": "confined", "policy": {"type": "srt", "ref": "p.json"}}, base_dir=tmp_path)


def test_a_policy_and_params_do_not_both_set_an_option(tmp_path) -> None:
    import pytest
    from mas.runtime.contracts.sandbox import sandbox_from_row

    (tmp_path / "p.json").write_text('{"deny_network": true}')
    row = {"plugin": "confined", "policy": {"type": "native", "ref": "p.json"}, "params": {"deny_network": False}}
    with pytest.raises(ValueError, match="set by both"):
        sandbox_from_row(row, base_dir=tmp_path)


def test_an_unknown_policy_type_and_a_missing_file_are_refused(tmp_path) -> None:
    import pytest
    from mas.runtime.contracts.sandbox import sandbox_from_row

    with pytest.raises(ValueError, match="unknown type 'seccomp'.*native"):
        sandbox_from_row({"plugin": "confined", "policy": {"type": "seccomp", "ref": "p.json"}}, base_dir=tmp_path)
    with pytest.raises(FileNotFoundError, match="p.json"):
        sandbox_from_row({"plugin": "confined", "policy": {"type": "native", "ref": "p.json"}}, base_dir=tmp_path)
