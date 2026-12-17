#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl secrets: values never printed, files written atomically, refs checked."""

from __future__ import annotations

import os
import stat
import sys
import types
from pathlib import Path

import pytest
from click.testing import CliRunner
from mas.ctl.cli.main import app
from mas.ctl.secrets import store as ctl_store
from mas.ctl.secrets import write as ctl_write
from mas.ctl.secrets.write import write_file_secret
from mas.runtime.secrets import SecretDenied, SecretRef, SecretRefError
from secret_fakes import CANARY

_POSIX = sys.platform != "win32"


def _store(tmp_path: Path) -> Path:
    return tmp_path / "store"


def _cli(*args: str, input: str | None = None):
    return CliRunner().invoke(app, list(args), input=input)


def test_list_walks_keyed_directories_and_never_prints_a_value(tmp_path: Path) -> None:
    store = _store(tmp_path)
    write_file_secret(store, "openai", CANARY)
    write_file_secret(store, "mcp", "b", key="bearer")
    write_file_secret(store, "mcp", "c", key="value")
    result = _cli("--secrets-dir", str(store), "secrets", "list")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["mcp/bearer  present", "mcp/value  present", "openai/value  present"]
    assert CANARY not in result.output


def test_list_refuses_the_env_store(tmp_path: Path) -> None:
    write_file_secret(tmp_path, "file-only", CANARY)
    result = _cli("--secrets-dir", str(tmp_path), "--secret-store", "env", "secrets", "list")
    assert result.exit_code != 0
    assert "cannot be listed" in result.output and "file-only" not in result.output


@pytest.mark.skipif(not _POSIX, reason="POSIX modes")
def test_write_file_secret_is_0400_and_leaves_no_temporary(tmp_path: Path) -> None:
    store = _store(tmp_path)
    write_file_secret(store, "openai", "first")
    path = write_file_secret(store, "openai", "second")
    assert stat.S_IMODE(path.stat().st_mode) == 0o400
    assert path.read_text() == "second"
    assert sorted(p.name for p in store.iterdir()) == [".gitignore", "openai"]


def test_write_file_secret_removes_the_temporary_on_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)

    def boom(*_a: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ctl_write.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        write_file_secret(store, "openai", "v")
    assert sorted(p.name for p in store.iterdir()) == [".gitignore"]


def test_write_file_secret_never_replaces_a_keyed_directory_and_refuses_the_reverse(tmp_path: Path) -> None:
    store = _store(tmp_path)
    write_file_secret(store, "mcp", "b", key="bearer")
    assert write_file_secret(store, "mcp", "x") == store / "mcp" / "value"
    assert (store / "mcp" / "bearer").read_text() == "b"
    write_file_secret(store, "openai", "a")
    with pytest.raises(PermissionError, match="not a directory"):
        write_file_secret(store, "openai", "x", key="bearer")


@pytest.mark.skipif(not _POSIX, reason="POSIX owners")
def test_write_file_secret_refuses_a_keyed_directory_of_another_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_file_secret(tmp_path / "s", "svc", "a", key="one")
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(tmp_path / "s").st_uid + 1)
    with pytest.raises(PermissionError, match="not owned"):
        write_file_secret(tmp_path / "s", "svc", "b", key="two")


def test_write_file_secret_refuses_bad_names_values_and_sizes(tmp_path: Path) -> None:
    with pytest.raises(SecretDenied, match="not a valid secret value") as caught:
        write_file_secret(tmp_path / "s", "openai", f"{CANARY}\r\nX: y")
    assert CANARY not in str(caught.value)
    with pytest.raises(SecretRefError, match="not a secret name"):
        write_file_secret(tmp_path / "s", "openai\n", "x")
    with pytest.raises(SecretRefError, match="not a secret name"):
        write_file_secret(tmp_path / "s", "openai", "x", key="value\n")
    with pytest.raises(SecretDenied, match="too large"):
        write_file_secret(tmp_path / "s", "big", b"a" * 11, max_bytes=10)
    assert not (tmp_path / "s").exists()


@pytest.mark.skipif(not _POSIX, reason="POSIX modes")
def test_init_creates_0700_and_never_changes_an_existing_directory(tmp_path: Path) -> None:
    store = tmp_path / "ws" / ".mas" / "secrets"
    result = _cli("--secrets-dir", str(store), "secrets", "init")
    assert result.exit_code == 0, result.output
    assert (store / ".gitignore").read_text() == "*\n"
    assert stat.S_IMODE(store.stat().st_mode) == 0o700
    loose = tmp_path / "loose"
    loose.mkdir()
    os.chmod(loose, 0o755)
    result = _cli("--secrets-dir", str(loose), "secrets", "init")
    assert result.exit_code != 0 and "group or world" in result.output
    assert stat.S_IMODE(loose.stat().st_mode) == 0o755


@pytest.mark.skipif(not _POSIX, reason="POSIX symlinks")
def test_init_and_the_store_resolve_a_symlinked_root_the_same_way(tmp_path: Path) -> None:
    real = tmp_path / "real"
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    real.mkdir(mode=0o700)
    assert ctl_write.init_secrets_dir(link) == real.resolve()
    write_file_secret(link, "openai", "tok")
    assert ctl_store.build_resolver(directory=link).reveal(SecretRef("openai")) == "tok"


def test_set_reads_stdin_strips_one_crlf_and_refuses_over_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mas.library.standard.plugins.secrets import file_store

    store = _store(tmp_path)
    result = _cli("--secrets-dir", str(store), "secrets", "set", "openai", input="tok\r\n")
    assert result.exit_code == 0, result.output
    assert (store / "openai").read_bytes() == b"tok"
    monkeypatch.setattr(file_store, "DEFAULT_MAX_BYTES", 10)
    result = _cli("--secrets-dir", str(store), "secrets", "set", "big", input="a" * 50)
    assert result.exit_code != 0 and "larger than 10 bytes" in result.output
    assert not (store / "big").exists()
    ok = _cli("--secrets-dir", str(store), "secrets", "set", "ok", input="a" * 10 + "\r\n")
    assert ok.exit_code == 0, ok.output


@pytest.mark.parametrize(
    "extra", [["sk-canary-Vq12"], ["sk-canary-Vq12", "more"], ["-sk-canary-Vq12"], ["--sk-canary-Vq12"]]
)
def test_set_refuses_a_value_on_the_command_line_without_printing_it(tmp_path: Path, extra: list[str]) -> None:
    # kills: Click's "Got unexpected extra argument (<value>)" / "No such option" echoing the secret
    store = _store(tmp_path)
    result = _cli("--secrets-dir", str(store), "secrets", "set", "openai", *extra, input="tok\n")
    assert result.exit_code == 2
    assert "sk-canary-Vq12" not in result.output
    assert "never from the command line" in result.output
    assert not (store / "openai").exists()


def test_set_on_a_terminal_prompts_hidden_with_confirmation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.ctl.cli.commands import secrets as cmd

    store = _store(tmp_path)
    monkeypatch.setattr(cmd, "sys", types.SimpleNamespace(stdin=types.SimpleNamespace(isatty=lambda: True)))
    result = _cli("--secrets-dir", str(store), "secrets", "set", "openai", input=f"{CANARY}\n{CANARY}\n")
    assert result.exit_code == 0, result.output
    assert CANARY not in result.output
    assert "Repeat for confirmation" in result.output
    assert (store / "openai").read_text() == CANARY


def test_import_env_writes_known_variables_and_skips_the_rest(tmp_path: Path) -> None:
    store = _store(tmp_path)
    env = tmp_path / ".env"
    env.write_text(
        "OPENAI_API_KEY=sk-one # personal key\nMAS_SECRET_MCP_UPSTREAM__BEARER='tok'\nDEBUG=1\n",
        encoding="utf-8",
    )
    result = _cli("--secrets-dir", str(store), "secrets", "import-env", str(env))
    assert result.exit_code == 0, result.output
    assert (store / "openai").read_text() == "sk-one"
    assert (store / "mcp-upstream" / "bearer").read_text() == "tok"
    assert "skipped DEBUG" in result.output
    assert not (store / "debug").exists()
    missing = _cli("--secrets-dir", str(store), "secrets", "import-env", CANARY)
    assert missing.exit_code != 0 and "no such dotenv file" in missing.output
    assert CANARY not in missing.output


@pytest.mark.parametrize(
    "args",
    [["secrets", "set", "openai"], ["secrets", "init"], ["secrets", "import-env", "ENVFILE"]],
)
def test_write_subcommands_refuse_the_env_store_and_write_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=tok\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    args = [str(env_file) if a == "ENVFILE" else a for a in args]
    result = _cli("--secret-store", "env", *args, input="tok\n")
    assert result.exit_code != 0
    assert "the env store reads MAS_SECRET_* variables" in result.output
    assert "--secret-store file" in result.output
    assert not (work / ".mas").exists()


class FixedGenerator:
    PARAMS_SCHEMA = {"type": "object", "properties": {"tag": {"type": "string"}}, "additionalProperties": False}

    def generate(self, ref, params):
        return b"fixed-" + str(params.get("tag", "")).encode()


class RacingGenerator:
    """Writes the secret itself between the caller's check and its write: another process won the race."""

    PARAMS_SCHEMA = {"type": "object"}
    store: Path

    def generate(self, ref, params):
        (self.store / "member-key").write_bytes(b"winner")
        return b"loser"


@pytest.fixture
def custom_generator():
    """A third-party generator, registered by URN and shortcut like any library plugin."""
    from mas.runtime.registry import register_plugin, unregister_plugin

    urn = "mas.secret_generator.test-fixed"
    register_plugin(urn, FixedGenerator, shortcuts=["test-fixed"], attributes={"plugin_type": "secret_generator"})
    yield "test-fixed"
    unregister_plugin(urn)


def test_generate_writes_a_fresh_ed25519_seed_and_keeps_one_that_exists(tmp_path: Path) -> None:
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    store = _store(tmp_path)
    args = ("--secrets-dir", str(store), "secrets", "generate", "--type", "ed25519-seed")
    first = _cli(*args, "member-key", "outsider-key")
    assert first.exit_code == 0, first.output
    assert first.output.splitlines() == ["member-key  created", "outsider-key  created"]
    seed = (store / "member-key").read_bytes()
    raw = base64.b64decode(seed, validate=True)
    assert len(raw) == 32
    Ed25519PrivateKey.from_private_bytes(raw)  # loads as an Ed25519 key
    assert seed != (store / "outsider-key").read_bytes()
    if _POSIX:
        assert stat.S_IMODE((store / "member-key").stat().st_mode) == 0o400
    again = _cli(*args, "member-key")
    assert again.output.splitlines() == ["member-key  kept"] and (store / "member-key").read_bytes() == seed
    forced = _cli(*args, "--force", "member-key")
    assert forced.output.splitlines() == ["member-key  replaced"] and (store / "member-key").read_bytes() != seed
    assert seed.decode() not in first.output + again.output + forced.output


def test_generate_needs_a_type_and_names_the_known_ones_for_an_unknown_one(tmp_path: Path) -> None:
    store = _store(tmp_path)
    missing = _cli("--secrets-dir", str(store), "secrets", "generate", "k")
    assert missing.exit_code != 0 and "--type" in missing.output
    unknown = _cli("--secrets-dir", str(store), "secrets", "generate", "--type", "nope", "k")
    assert unknown.exit_code != 0
    assert "known generators: ed25519-seed" in unknown.output and "random-bytes" in unknown.output
    assert not (store / "k").exists()
    not_a_generator = _cli("--secrets-dir", str(store), "secrets", "generate", "--type", "file", "k")
    assert not_a_generator.exit_code != 0 and "is not a secret generator" in not_a_generator.output


def test_random_bytes_needs_both_params_and_writes_the_encoding_asked(tmp_path: Path) -> None:
    import base64

    store = _store(tmp_path)
    args = ("--secrets-dir", str(store), "secrets", "generate", "--type", "random-bytes")
    for params in (
        [],
        ["--param", "bytes=8"],
        ["--param", "encoding=hex"],
        ["--param", "bytes=0", "--param", "encoding=hex"],
    ):
        result = _cli(*args, *params, "tok")
        assert result.exit_code != 0 and "random-bytes" in result.output, params
    assert not (store / "tok").exists()
    assert _cli(*args, "--param", "bytes=8", "--param", "encoding=hex", "h").exit_code == 0
    assert _cli(*args, "--param", "bytes=8", "--param", "encoding=base64", "b").exit_code == 0
    assert len(bytes.fromhex((store / "h").read_text())) == 8
    assert len(base64.b64decode((store / "b").read_bytes(), validate=True)) == 8
    bad = _cli(*args, "--param", "bytes", "x")
    assert bad.exit_code != 0 and "KEY=VALUE" in bad.output


def test_a_third_party_generator_is_used_by_name(tmp_path: Path, custom_generator: str) -> None:
    store = _store(tmp_path)
    result = _cli(
        "--secrets-dir", str(store), "secrets", "generate", "--type", custom_generator, "--param", "tag=x", "k"
    )
    assert result.exit_code == 0, result.output
    assert (store / "k").read_bytes() == b"fixed-x"
    workspace = types.SimpleNamespace(
        root=tmp_path, _data={"secrets": {"generate": [{"name": "w", "type": "mas.secret_generator.test-fixed"}]}}
    )
    ctl_store.build_resolver(directory=store, store="file", workspace=workspace)
    assert (store / "w").read_bytes() == b"fixed-"


def test_generate_refuses_the_env_store(tmp_path: Path) -> None:
    result = _cli(
        "--secrets-dir", str(tmp_path), "--secret-store", "env", "secrets", "generate", "--type", "ed25519-seed", "k"
    )
    assert result.exit_code != 0 and "env store" in result.output


def _generate_workspace(tmp_path: Path, *entries: dict):
    return types.SimpleNamespace(root=tmp_path, _data={"secrets": {"generate": list(entries)}})


def test_the_workspace_generate_list_creates_missing_secrets_when_the_store_is_built(tmp_path: Path) -> None:
    store = _store(tmp_path)
    write_file_secret(store, "kept", "old")
    workspace = _generate_workspace(
        tmp_path,
        {"name": "member-key", "type": "ed25519-seed"},
        {"name": "kept", "type": "ed25519-seed"},
        {"name": "api-token", "type": "random-bytes", "params": {"bytes": 4, "encoding": "hex"}},
    )
    resolver = ctl_store.build_resolver(directory=store, store="file", workspace=workspace)
    assert resolver.describe(SecretRef(name="member-key")).present
    assert len((store / "api-token").read_text()) == 8
    assert (store / "kept").read_bytes() == b"old"
    seed = (store / "member-key").read_bytes()
    ctl_store.build_resolver(directory=store, store="file", workspace=workspace)
    assert (store / "member-key").read_bytes() == seed


def test_a_secret_that_is_not_listed_is_never_generated(tmp_path: Path) -> None:
    store = _store(tmp_path)
    workspace = _generate_workspace(tmp_path, {"name": "member-key", "type": "ed25519-seed"})
    resolver = ctl_store.build_resolver(directory=store, store="file", workspace=workspace)
    assert not resolver.describe(SecretRef(name="openai")).present
    assert not (store / "openai").exists()


def test_an_unknown_type_in_the_list_writes_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    workspace = _generate_workspace(
        tmp_path, {"name": "first", "type": "ed25519-seed"}, {"name": "second", "type": "nope"}
    )
    with pytest.raises(SecretRefError, match="known generators: ed25519-seed"):
        ctl_store.build_resolver(directory=store, store="file", workspace=workspace)
    assert not store.exists()


def test_generate_never_overwrites_a_secret_that_appears_after_the_check(tmp_path: Path) -> None:
    """Two processes generating one name at once end with one value: the loser links nothing over the winner's file."""
    from mas.runtime.registry import register_plugin, unregister_plugin

    store = ctl_write.init_secrets_dir(_store(tmp_path))

    RacingGenerator.store = store
    register_plugin("mas.secret_generator.test-racing", RacingGenerator, attributes={"plugin_type": "secret_generator"})
    try:
        assert ctl_write.generate_file_secret(store, "member-key", "mas.secret_generator.test-racing") == "kept"
    finally:
        unregister_plugin("mas.secret_generator.test-racing")
    assert (store / "member-key").read_bytes() == b"winner"
    assert sorted(p.name for p in store.iterdir()) == [".gitignore", "member-key"]  # no temporary file is left


@pytest.mark.parametrize("name", ["../x", "/etc/passwd", "UPPER", ""])
def test_generate_refuses_a_bad_name_before_it_looks_at_the_disk(tmp_path: Path, name: str) -> None:
    with pytest.raises(SecretRefError):
        ctl_write.generate_file_secret(_store(tmp_path), name, "ed25519-seed")


def test_generate_keeps_a_symlink_and_replaces_a_keyed_secret_only_with_force(tmp_path: Path) -> None:
    store = ctl_write.init_secrets_dir(_store(tmp_path))
    outside = tmp_path / "outside"
    outside.write_text("x")
    if _POSIX:
        (store / "linked").symlink_to(outside)
        assert ctl_write.generate_file_secret(store, "linked", "ed25519-seed") == "kept"
        assert outside.read_text() == "x"
    write_file_secret(store, "keyed", "old", key="seed")
    (store / "keyed" / "value").unlink(missing_ok=True)
    assert ctl_write.generate_file_secret(store, "keyed", "ed25519-seed") == "created"
    assert ctl_write.generate_file_secret(store, "keyed", "ed25519-seed") == "kept"
    assert ctl_write.generate_file_secret(store, "keyed", "ed25519-seed", force=True) == "replaced"


def test_a_generate_list_needs_the_file_store(tmp_path: Path) -> None:
    env = _generate_workspace(tmp_path, {"name": "k", "type": "ed25519-seed"})
    with pytest.raises(SecretRefError, match="file store"):
        ctl_store.build_resolver(directory=_store(tmp_path), store="env", workspace=env)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ("member-key", "'member-key' is not of type 'array'"),
        (["member-key"], "'member-key' is not of type 'object'"),
        ([{"type": "ed25519-seed"}], "secrets.generate.0.name is required"),
        ([{"name": 3, "type": "ed25519-seed"}], "3 is not of type 'string'"),
        ([{"name": "k"}], "secrets.generate.0.type is required"),
        ([{"name": "k", "type": ""}], "should be non-empty"),
        ([{"name": "k", "type": "ed25519-seed", "params": ["x"]}], "\\['x'\\] is not of type 'object'"),
        ([{"name": "k", "type": "ed25519-seed", "bytes": 3}], "secrets.generate.0.bytes is not a valid property"),
        ([{"name": "k", "type": "ed25519-seed"}, {"name": "k", "type": "ed25519-seed"}], "twice: k"),
    ],
)
def test_a_malformed_generate_list_is_refused_with_a_clear_error(tmp_path: Path, bad, message: str) -> None:
    ws = types.SimpleNamespace(root=tmp_path, _data={"secrets": {"generate": bad}})
    with pytest.raises(ValueError, match=message):
        ctl_store.build_resolver(directory=_store(tmp_path), store="file", workspace=ws)
    assert not _store(tmp_path).exists()


def test_params_a_generator_does_not_accept_are_refused_before_anything_is_written(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ws = _generate_workspace(tmp_path, {"name": "k", "type": "ed25519-seed", "params": {"bytes": 4}})
    with pytest.raises(SecretRefError, match="'ed25519-seed' for 'k': params .*bytes"):
        ctl_store.build_resolver(directory=store, store="file", workspace=ws)
    assert not (store / "k").exists()


@pytest.mark.skipif(not _POSIX, reason="POSIX modes")
def test_a_loose_store_directory_is_a_clean_error_for_generate(tmp_path: Path) -> None:
    store = ctl_write.init_secrets_dir(_store(tmp_path))
    store.chmod(0o755)
    ws = _generate_workspace(tmp_path, {"name": "k", "type": "ed25519-seed"})
    with pytest.raises(SecretRefError, match="cannot write"):
        ctl_store.build_resolver(directory=store, store="file", workspace=ws)


def _workspace(**secrets: object) -> types.SimpleNamespace:
    return types.SimpleNamespace(root=Path.cwd(), _data={"secrets": dict(secrets)})


def test_the_command_store_is_built_from_secrets_argv(tmp_path: Path) -> None:
    script = tmp_path / "get.py"
    script.write_text("import sys\nsys.stdout.write('v-' + sys.argv[1])\n")
    resolver = ctl_store.build_resolver(
        store="command", workspace=_workspace(argv=[sys.executable, str(script), "{name}"])
    )
    assert resolver.reveal(SecretRef("agent-key")) == "v-agent-key"


def test_the_command_store_needs_a_usable_argv() -> None:
    with pytest.raises(SecretRefError, match="needs secrets.argv"):
        ctl_store.build_resolver(store="command", workspace=_workspace())
    with pytest.raises(SecretRefError, match=r"must hold \{name\}"):
        ctl_store.build_resolver(store="command", workspace=_workspace(argv=["cat"]))
    with pytest.raises(SecretRefError, match="unknown secret store"):
        ctl_store.build_resolver(store="vault", workspace=_workspace())
