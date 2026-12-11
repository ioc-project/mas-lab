#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

"""Benchmark export/import commands."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, cast

from mas.lab.benchmark.cli.common import _get_trace_cache_dir, _resolve_run_manager_dir
from mas.lab.benchmark.run_manager import BenchmarkRunManager
from mas.lab.paths import read_results_rows, trace_path_cell
from mas.runtime.workspace_config import find_project_root

logger = logging.getLogger(__name__)

_YAML_SUFFIXES = {".yaml", ".yml"}
_GENERIC_RUN_DIR_NAMES = {"results", "output", "outputs", "benchmark", "benchmarks"}
_SOURCE_ALLOWED_TOP_LEVEL_DIRS = {
    "agents",
    "apps",
    "configs",
    "data",
    "datasets",
    "experiments",
    "overlays",
    "pipelines",
    "prompts",
    "skills",
    "tools",
}
_SOURCE_EXCLUDE_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
}
_SOURCE_SECRET_SUFFIXES = {
    ".pem",
    ".key",
    ".crt",
    ".cer",
    ".csr",
    ".p12",
    ".pfx",
    ".jks",
    ".der",
}
_SOURCE_EXCLUDE_FILE_NAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.test",
    ".env.development",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "known_hosts",
    "authorized_keys",
}
_SOURCE_ALLOWED_FILE_SUFFIXES = {
    ".yaml",
    ".yml",
    ".json",
    ".toml",
    ".csv",
    ".md",
    ".txt",
    ".py",
    ".sh",
    ".jinja",
    ".j2",
}


def _find_workspace_root(start: Path) -> Path | None:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    return find_project_root(current)


def _slugify(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-")
    return text or "benchmark"


def _archive_source_path(path: Path, workspace_root: Path | None) -> Path:
    resolved = path.resolve()
    if workspace_root is not None:
        try:
            return Path("source") / resolved.relative_to(workspace_root)
        except ValueError:
            pass
    digest = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:10]
    return Path("source") / "external" / f"{digest}-{resolved.name}"


def _maybe_resolve_path(raw: str, base_dir: Path) -> Path | None:
    text = (raw or "").strip()
    if not text:
        return None
    if "\n" in text or "\r" in text:
        return None
    if len(text) > 240:
        return None
    if text.startswith(("env:", "http://", "https://", "library:", "pkg:", "package:")):
        return None
    if "{" in text or "}" in text:
        return None
    if not (
        text.startswith((".", "~", "/"))
        or any(text.endswith(suffix) for suffix in (".yaml", ".yml", ".json", ".csv", ".md"))
        or "/" in text
        or "\\" in text
    ):
        return None
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = (base_dir / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        return candidate if candidate.exists() else None
    except OSError:
        return None


def _iter_string_fields(node: Any) -> list[tuple[str | None, str]]:
    out: list[tuple[str | None, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str):
                out.append((str(key), value))
            else:
                out.extend(_iter_string_fields(value))
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, str):
                out.append((None, value))
            else:
                out.extend(_iter_string_fields(value))
    return out


def _is_sensitive_source_path(path: Path) -> bool:
    name = path.name.lower()
    if name.startswith(".env") or name in _SOURCE_EXCLUDE_FILE_NAMES:
        return True
    if path.suffix.lower() in _SOURCE_SECRET_SUFFIXES:
        return True
    if "private" in name and "key" in name:
        return True
    if "cert" in name and path.suffix.lower() in {".pem", ".crt", ".cer"}:
        return True
    return False


def _is_collectable_source_path(path: Path, *, workspace_root: Path | None, hidden_base: Path | None = None) -> bool:
    """Whether ``path`` may go into the bundle.

    Inside a lab (``workspace_root``) the top-level allowlist applies. With no lab root, ``hidden_base`` (the folder
    the walk started from) stands in for it: a hidden component below it is skipped just the same.
    """
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return False
    hidden_scope: tuple[str, ...] = ()
    if workspace_root is not None:
        try:
            rel = resolved.relative_to(workspace_root)
        except ValueError:
            return False
        if rel.parts and rel.parts[0] not in _SOURCE_ALLOWED_TOP_LEVEL_DIRS:
            return False
        hidden_scope = rel.parts
    elif hidden_base is not None:
        try:
            hidden_scope = resolved.relative_to(hidden_base.resolve(strict=False)).parts
        except ValueError:
            hidden_scope = resolved.parts
    if any(part.lower() in _SOURCE_EXCLUDE_DIRS for part in resolved.parts):
        return False
    # Hidden folders are not part of a lab's spec.
    if any(part.startswith(".") for part in hidden_scope):
        return False
    if _is_sensitive_source_path(resolved):
        return False
    return True


def _iter_allowed_source_files(
    root: Path, *, workspace_root: Path | None, hidden_base: Path | None = None
) -> list[Path]:
    resolved_root = root.resolve(strict=False)
    if not resolved_root.exists():
        return []
    if hidden_base is None:
        hidden_base = resolved_root
    if not _is_collectable_source_path(resolved_root, workspace_root=workspace_root, hidden_base=hidden_base):
        return []

    files: list[Path] = []
    for current, dirnames, filenames in os.walk(resolved_root):
        current_path = Path(current).resolve(strict=False)
        dirnames[:] = [
            dirname
            for dirname in dirnames
            if _is_collectable_source_path(
                (current_path / dirname).resolve(strict=False),
                workspace_root=workspace_root,
                hidden_base=hidden_base,
            )
        ]

        for filename in sorted(filenames):
            candidate = (current_path / filename).resolve(strict=False)
            if not candidate.is_file():
                continue
            if _is_sensitive_source_path(candidate):
                continue
            if candidate.suffix.lower() not in _SOURCE_ALLOWED_FILE_SUFFIXES:
                continue
            if workspace_root is not None:
                try:
                    candidate.relative_to(workspace_root)
                except ValueError:
                    continue
            files.append(candidate)
    return sorted(set(files))


def _manifest_source_entries(
    source_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [{"archive_path": entry["archive_path"], "kind": entry["kind"]} for entry in source_entries]


def _scan_source_entries_for_secrets(source_entries: list[dict[str, Any]]) -> list[str]:
    flagged: list[str] = []
    for entry in source_entries:
        original = entry.get("original_path")
        if not original:
            continue
        path = Path(original)
        try:
            if path.exists() and _is_sensitive_source_path(path):
                flagged.append(original)
        except OSError:
            continue
    return sorted(set(flagged))


def _safe_destination(root: Path, member_name: str) -> Path:
    text = member_name.replace("\\", "/").strip()
    if not text or text == ".":
        return root.resolve()
    if text.startswith("/"):
        raise ValueError(f"Refusing to extract absolute member path: {member_name!r}")
    rel_path = PurePosixPath(text)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"Refusing to extract path traversal member: {member_name!r}")
    safe_parts = [part for part in rel_path.parts if part not in ("", ".")]
    if not safe_parts:
        raise ValueError(f"Refusing to extract empty member path: {member_name!r}")
    dest = (root / Path(*safe_parts)).resolve(strict=False)
    if not dest.is_relative_to(root.resolve()):
        raise ValueError(f"Refusing to extract member outside root: {member_name!r}")
    return dest


def _safe_manifest_path(root: Path, value: str | None, *, label: str) -> Path:
    text = (value or "").replace("\\", "/").strip()
    if not text:
        raise ValueError(f"Refusing to use empty {label} from archive manifest.")
    if text.startswith("/"):
        raise ValueError(f"Refusing to use absolute {label}: {value!r}")
    rel_path = PurePosixPath(text)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"Refusing to use traversal in {label}: {value!r}")
    safe_parts = [part for part in rel_path.parts if part not in ("", ".")]
    if not safe_parts:
        raise ValueError(f"Refusing to use empty {label}: {value!r}")
    dest = (root / Path(*safe_parts)).resolve(strict=False)
    if not dest.is_relative_to(root.resolve()):
        raise ValueError(f"Refusing to use {label} outside root: {value!r}")
    return dest


def _safe_link_target(root: Path, dest: Path, linkname: str) -> Path:
    text = (linkname or "").replace("\\", "/").strip()
    if not text:
        raise ValueError("Refusing to extract empty link target from archive.")
    if text.startswith("/"):
        raise ValueError(f"Refusing to extract absolute link target: {linkname!r}")
    rel_path = PurePosixPath(text)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"Refusing to extract link target outside root: {linkname!r}")
    candidate = (dest.parent / Path(*[part for part in rel_path.parts if part not in ("", ".")])).resolve(strict=False)
    if not candidate.is_relative_to(root.resolve()):
        raise ValueError(f"Refusing to extract link target outside root: {linkname!r}")
    return candidate


def _collect_source_bundle(experiment_yaml: Path) -> dict[str, Any]:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    workspace_root = _find_workspace_root(experiment_yaml)
    hidden_base = experiment_yaml.resolve().parent  # no lab root: hidden folders below here are still skipped
    source_entries: dict[str, dict[str, Any]] = {}
    pending_yaml: list[Path] = [experiment_yaml.resolve()]
    seen_yaml: set[Path] = set()

    def _add_entry(path: Path, *, kind: str | None = None) -> None:
        resolved = path.resolve(strict=False)
        if not _is_collectable_source_path(resolved, workspace_root=workspace_root, hidden_base=hidden_base):
            return

        if resolved.is_file():
            if not _is_sensitive_source_path(resolved):
                if resolved.suffix.lower() in _SOURCE_ALLOWED_FILE_SUFFIXES:
                    arcname = _archive_source_path(resolved, workspace_root).as_posix()
                    source_entries[arcname] = {
                        "original_path": str(resolved),
                        "archive_path": arcname,
                        "kind": "file",
                    }
            return

        for candidate in _iter_allowed_source_files(resolved, workspace_root=workspace_root, hidden_base=hidden_base):
            arcname = _archive_source_path(candidate, workspace_root).as_posix()
            source_entries[arcname] = {
                "original_path": str(candidate),
                "archive_path": arcname,
                "kind": "file",
            }

    _add_entry(experiment_yaml.parent, kind="dir")

    while pending_yaml:
        yaml_path = pending_yaml.pop()
        if yaml_path in seen_yaml or not yaml_path.exists():
            continue
        seen_yaml.add(yaml_path)
        try:
            doc = safe_yaml_load(yaml_path.read_text(encoding="utf-8")) or {}
        except Exception:
            logger.debug("suppressed", exc_info=True)
            continue

        for key, raw in _iter_string_fields(doc):
            resolved = _maybe_resolve_path(raw, yaml_path.parent)
            if resolved is None:
                continue
            if key == "manifest":
                _add_entry(resolved.parent, kind="app_root")
            elif resolved.is_dir() or key == "configs_dir":
                _add_entry(resolved, kind="dir")
            else:
                _add_entry(resolved, kind="file")
            if resolved.is_file() and resolved.suffix.lower() in _YAML_SUFFIXES:
                pending_yaml.append(resolved)

    experiment_arc = _archive_source_path(experiment_yaml.resolve(), workspace_root).as_posix()
    return {
        "workspace_root": str(workspace_root) if workspace_root is not None else None,
        "experiment_yaml_path": str(experiment_yaml.resolve()),
        "experiment_yaml_archive_path": experiment_arc,
        "entries": sorted(source_entries.values(), key=lambda item: item["archive_path"]),
    }


def _default_import_dirname(run_dir_basename: str, experiment_name: str) -> str:
    if run_dir_basename.lower() not in _GENERIC_RUN_DIR_NAMES:
        return run_dir_basename
    return _slugify(experiment_name)


def _load_manifest_from_tarball(tarball: Path) -> dict[str, Any]:
    import json as _json
    import tarfile

    with tarfile.open(tarball, "r:gz") as tar:
        try:
            mf_member = tar.getmember("MANIFEST.json")
        except KeyError as exc:
            raise ValueError("Archive is missing MANIFEST.json — was it created by 'benchmark export'?") from exc
        extracted = tar.extractfile(mf_member)
        if extracted is None:
            raise ValueError("Archive MANIFEST.json could not be read.")
        return _json.loads(extracted.read())


def _default_hf_path_from_manifest(manifest: dict[str, Any]) -> str:
    experiment = _slugify(str(manifest.get("experiment_name") or "benchmark"))
    run = _slugify(str(manifest.get("run_dir_basename") or "run"))
    return f"benchmarks/{experiment}/{run}/bundle.tar.gz"


def _require_hf_token(token: str | None = None) -> str:
    value = (token or "").strip()
    if not value:
        raise ValueError("Hugging Face token is required (--token, --token-file, or secret hf)")
    return value


def _normalize_hf_visibility(value: str | None) -> str:
    visibility = (value or "private").strip().lower()
    if visibility not in {"private", "public"}:
        raise ValueError("HF visibility must be one of: private, public")
    return visibility


def _extract_commit_sha(result: Any) -> str | None:
    if result is None:
        return None
    if isinstance(result, dict):
        for key in ("oid", "sha", "commit_id"):
            value = result.get(key)
            if value:
                return str(value)
        return None
    for attr in ("oid", "sha", "commit_id"):
        value = getattr(result, attr, None)
        if value:
            return str(value)
    return None


def _verify_sha256(path: Path, expected: str | None) -> None:
    if not expected:
        return
    normalized = expected.strip().lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", normalized):
        raise ValueError("Expected SHA-256 must be a 64-character hex value.")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != normalized:
        raise ValueError(f"SHA-256 mismatch for {path}: expected {normalized}, got {actual}")


def publish_hf_command(args) -> int:
    """Upload a benchmark archive tarball to a Hugging Face dataset repository.

    This is intentionally a thin transport layer over ``benchmark export``:
    the tarball remains the canonical reproducibility artifact, and HF stores
    that artifact without repacking or changing its contents.
    """
    from huggingface_hub import HfApi

    tarball = Path(args.tarball).expanduser().resolve()
    if not tarball.exists():
        logger.error("Archive not found: %s", tarball)
        return 1

    repo_id = str(args.repo_id).strip()
    if not repo_id:
        logger.error("--repo-id is required")
        return 1

    try:
        manifest = _load_manifest_from_tarball(tarball)
        token = _require_hf_token(getattr(args, "token", None))
        visibility = _normalize_hf_visibility(getattr(args, "visibility", None))
        revision = (getattr(args, "revision", "") or "main").strip() or "main"
        create_pr = bool(getattr(args, "create_pr", True))
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    path_in_repo = str(getattr(args, "path_in_repo", "") or "").strip() or _default_hf_path_from_manifest(manifest)

    print(f"\nPublishing benchmark archive {tarball.name}")
    print(f"  Repo:   {repo_id}")
    print(f"  Path:   {path_in_repo}")
    print(f"  Visibility: {visibility}")
    print(f"  Revision: {revision}")
    print(f"  Review PR: {'yes' if create_pr else 'no'}")

    api = HfApi(token=token)
    api.create_repo(
        repo_id=repo_id,
        repo_type="dataset",
        private=(visibility == "private"),
        visibility=cast(Any, visibility),
        exist_ok=True,
    )
    result = api.upload_file(
        path_or_fileobj=str(tarball),
        path_in_repo=path_in_repo,
        repo_id=repo_id,
        repo_type="dataset",
        revision=revision,
        create_pr=create_pr,
        commit_message=f"Upload benchmark archive {manifest.get('run_dir_basename', tarball.stem)}",
    )
    commit_sha = _extract_commit_sha(result)
    if commit_sha:
        print(f"  Commit SHA: {commit_sha}")
        print(f"\n✓ Uploaded to https://huggingface.co/datasets/{repo_id}/commit/{commit_sha}")
    else:
        print(
            "\n✓ Uploaded to "
            f"https://huggingface.co/datasets/{repo_id}/tree/{revision}/"
            f"{path_in_repo.rsplit('/', 1)[0]}"
        )
    return 0


def import_hf_command(args) -> int:
    """Download a benchmark archive from Hugging Face and restore it locally.

    The downloaded artifact is passed straight into ``import_command`` so the
    existing restore logic remains the single source of truth.
    """
    from types import SimpleNamespace

    from huggingface_hub import hf_hub_download

    repo_id = str(args.repo_id).strip()
    path_in_repo = str(args.path_in_repo).strip()
    if not repo_id:
        logger.error("--repo-id is required")
        return 1
    if not path_in_repo:
        logger.error("PATH_IN_REPO is required")
        return 1

    try:
        dry_run = bool(getattr(args, "dry_run", False))
        raw_token = getattr(args, "token", None)
        if dry_run:
            token = (raw_token or "").strip() or None
        else:
            token = _require_hf_token(raw_token)
        revision = getattr(args, "revision", None)
        expected_sha256 = (getattr(args, "sha256", "") or "").strip()
        if revision is not None:
            revision = str(revision).strip() or None
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    download_root = Path(tempfile.mkdtemp(prefix="mas-lab-hf-import-"))
    print("\nDownloading benchmark archive")
    print(f"  Repo:   {repo_id}")
    print(f"  Path:   {path_in_repo}")
    if revision:
        print(f"  Revision: {revision}")
    if expected_sha256:
        print(f"  Expected SHA-256: {expected_sha256}")
    print(f"  Cache:  {download_root}")

    try:
        tarball = Path(
            hf_hub_download(
                repo_id=repo_id,
                repo_type="dataset",
                filename=path_in_repo,
                token=token,
                revision=revision,
                local_dir=str(download_root),
            )
        ).resolve()
        _verify_sha256(tarball, expected_sha256)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    inner_args = SimpleNamespace(
        tarball=tarball,
        output_dir=getattr(args, "output_dir", None),
        trace_cache_dir=getattr(args, "trace_cache_dir", None),
        dry_run=getattr(args, "dry_run", False),
    )
    return import_command(inner_args)


def export_command(args) -> int:
    """Pack a benchmark run into a portable .tar.gz archive.

    The archive layout::

        source/                            ← minimal rerun inputs recovered from experiment YAML
            experiments/...                ← experiment directory (pipelines, local YAMLs)
            datasets/...                   ← referenced dataset YAMLs
            apps/...                       ← referenced MAS app tree(s)
        <run folder>/                      ← benchmark output dir
            metadata.yaml
            results.csv
            plots/
            <scenario>/item<n>/r<n>/
                traces/events.jsonl
                traces/otel_spans.jsonl    (if present)
                ...
        trace-cache/                       ← referenced trace-cache entries
            <run_hash>/
                events.jsonl
                run_info.json
                ...
        MANIFEST.json                      ← import metadata

    The source bundle is intentionally minimal: it only includes the local
    experiment inputs needed to understand or re-run the benchmark later,
    while the benchmark output + trace-cache preserve the actual observed run.
    """
    import json as _json
    import tarfile

    run = args.run
    include_trace_cache = getattr(args, "include_trace_cache", True)
    dry_run = getattr(args, "dry_run", False)

    run_manager = BenchmarkRunManager(benchmarks_root=_resolve_run_manager_dir(getattr(args, "output_dir", None)))

    result = run_manager.get_run(run)
    if not result:
        # Fallback: match by experiment_name
        for run_info in run_manager.list_runs():
            if run_info.experiment_name == run:
                result = run_manager.get_run(str(run_info.run_dir))
                break
    if not result:
        logger.error("Benchmark not found: %s", run)
        return 1

    metadata, run_dir = result
    run_dir = run_dir.resolve()

    # Determine output path
    out_path = getattr(args, "output", None)
    if out_path is None:
        out_path = Path.cwd() / f"{run_dir.name}.tar.gz"
    out_path = Path(out_path).expanduser().resolve()

    print(f"\nExporting benchmark {run_dir.name} → {out_path}")
    print(f"  Run dir:  {run_dir}")

    source_bundle = _collect_source_bundle(Path(metadata.experiment_yaml_path))
    source_entries = source_bundle["entries"]
    flagged_secrets = _scan_source_entries_for_secrets(source_entries)
    if flagged_secrets:
        raise ValueError(
            "Refusing to export benchmark archive: sensitive files were discovered in the source bundle: "
            + ", ".join(flagged_secrets)
        )
    print(f"  Source entries: {len(source_entries)}")

    # Collect trace-cache entries referenced in results.csv / metadata
    trace_dirs: list[Path] = []
    if include_trace_cache:
        explicit_tc = getattr(args, "trace_cache_dir", None)
        tc_root = _get_trace_cache_dir(explicit=explicit_tc).resolve()
        results_csv = run_dir / "results.csv"
        if results_csv.exists():
            for row in read_results_rows(results_csv):
                trace_path_str = row.get("trace_path", "")
                if trace_path_str:
                    tp = Path(trace_path_str)
                    # tc_entry = the direct child of tc_root that holds this trace
                    # e.g. tc_root/<hash>/traces/events.jsonl → tc_root/<hash>
                    try:
                        tc_entry = tc_root / tp.relative_to(tc_root.resolve()).parts[0]
                    except (ValueError, IndexError):
                        # Fallback: walk up until a direct child of tc_root
                        tc_entry = tp.parent
                        while tc_entry.parent != tc_root and tc_entry.parent != tc_entry:
                            tc_entry = tc_entry.parent
                    if tc_entry.exists() and tc_entry.parent == tc_root:
                        trace_dirs.append(tc_entry.resolve())
        trace_dirs = list({str(d): d for d in trace_dirs}.values())  # deduplicate
        print(f"  Trace-cache entries: {len(trace_dirs)}")

    # Count total run_info.json entries in the benchmark dir (= expected run count)
    total_runs = sum(1 for _ in run_dir.rglob("run_info.json"))

    # Build MANIFEST
    manifest = {
        "experiment_name": metadata.experiment_name,
        # "experiment_yaml_path": metadata.experiment_yaml_path,
        "experiment_yaml_archive_path": source_bundle["experiment_yaml_archive_path"],
        "run_dir_basename": run_dir.name,
        "has_trace_cache": bool(trace_dirs),
        "total_runs": total_runs,
        "trace_cache_entry_names": [d.name for d in trace_dirs],
        "source_entries": _manifest_source_entries(source_entries),
    }

    if dry_run:
        print("\n  [dry-run — nothing written]")
        print(f"  Would create: {out_path}")
        print(f"  Benchmark dir: {run_dir}")
        for entry in source_entries:
            print(f"  Source:       {entry['original_path']}")
        for td in trace_dirs:
            print(f"  Trace-cache:  {td}")
        return 0

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as mf:
        _json.dump(manifest, mf, indent=2)
        manifest_path = Path(mf.name)

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out_path, "w:gz") as tar:
            # Add MANIFEST.json at archive root
            tar.add(manifest_path, arcname="MANIFEST.json", filter=_anonymous)
            # Add benchmark run dir
            tar.add(run_dir, arcname=run_dir.name, filter=_anonymous)
            # Add reproducibility source inputs
            for entry in source_entries:
                if Path(entry["original_path"]).is_dir():
                    continue
                tar.add(entry["original_path"], arcname=entry["archive_path"], filter=_anonymous)
            # Add trace-cache entries, without their refs: they name this machine's run folders
            for tc_dir in trace_dirs:
                tar.add(tc_dir, arcname=f"trace-cache/{tc_dir.name}", filter=_entry_member)
    finally:
        manifest_path.unlink(missing_ok=True)

    size_mb = out_path.stat().st_size / 1_048_576
    print(f"\n✓ Exported {size_mb:.1f} MB → {out_path}")
    print(f"\nTo restore:\n  mas-lab benchmark import {out_path}")
    print(f"\nTo restore to a temp directory:\n  mas-lab benchmark import {out_path} \\")
    print("      --output-dir /tmp/test-bench --trace-cache /tmp/test-trace-cache")
    return 0


_EMBED_FILE_LIMIT = 2000


def embed_experiment_sources(experiment_yaml: Path, run_dir: Path) -> Path:
    """Copy the experiment's folder into ``<run_dir>/_repro/source`` and return the copy of the experiment.

    A run whose experiment sits outside the workspace and the home folder has no portable spelling for it;
    the copy makes the run folder carry what a resume or ``show`` reads (the layout ``benchmark import``
    restores a bundle into). Only the experiment's own folder is copied (text, YAML and script files, no
    secrets), so its relative references keep working; a folder of more than ``_EMBED_FILE_LIMIT`` files is
    refused, with the way out in the message.
    """
    experiment_yaml = experiment_yaml.resolve()
    folder = experiment_yaml.parent
    repro = run_dir / "_repro" / "source"
    copied = 0
    for current, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]
        for name in filenames:
            source = Path(current) / name
            if source.suffix.lower() not in _SOURCE_ALLOWED_FILE_SUFFIXES or _is_sensitive_source_path(source):
                continue
            copied += 1
            if copied > _EMBED_FILE_LIMIT:
                raise ValueError(
                    f"the experiment folder {folder.name!r} holds more than {_EMBED_FILE_LIMIT} files to keep "
                    "with the run: move the experiment into its own folder, or into a workspace "
                    "(a folder with config.yaml)"
                )
            target = repro / source.relative_to(folder)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return repro / experiment_yaml.name


def _anonymous(member: tarfile.TarInfo) -> tarfile.TarInfo:
    """Archive filter: the bundle does not name the user or group that owned the files."""
    member.uid = member.gid = 0
    member.uname = member.gname = ""
    return member


def _entry_member(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Archive filter of a trace-cache entry: its ``refs`` stay out (they name this machine's run folders)."""
    from mas.lab.benchmark.cache.refs import REFS

    return None if PurePosixPath(member.name).parts[2:3] == (REFS,) else _anonymous(member)


def _relocate_trace_paths(results_csv: Path, trace_cache: Path, entry_names: set[str]) -> None:
    """Rewrite the ``trace_path`` cells that name a trace-cache entry so they reach it from *results_csv*."""
    import csv

    with results_csv.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        fieldnames = reader.fieldnames or []
        rows = list(reader)
    for row in rows:
        parts = Path(row.get("trace_path", "")).parts
        for i, part in enumerate(parts):
            if part in entry_names:
                row["trace_path"] = trace_path_cell(trace_cache.joinpath(*parts[i:]), results_csv.parent)
                break
    with results_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def import_command(args) -> int:
    """Restore a benchmark archive produced by ``benchmark export``.

    Restores three kinds of content:

    - the benchmark output directory itself (results, run_info, plots, per-run traces)
    - the referenced trace-cache entries needed for replay / inspection
    - the bundled experiment source inputs under ``<output_dir>/_repro/source``

    During import, absolute paths in ``metadata.yaml`` are patched so the
    restored benchmark points at the imported output directory. When a bundled
    experiment YAML is present, ``experiment_yaml_path`` is redirected to that
    restored copy rather than the original machine-local source path.
    """
    import tarfile

    tarball = Path(args.tarball).expanduser().resolve()
    dry_run = getattr(args, "dry_run", False)

    if not tarball.exists():
        logger.error("Archive not found: %s", tarball)
        return 1

    try:
        manifest = _load_manifest_from_tarball(tarball)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    run_dir_basename = manifest["run_dir_basename"]
    has_trace_cache = manifest.get("has_trace_cache", False)
    total_runs = manifest.get("total_runs", len(manifest.get("trace_cache_entry_names", [])))
    tc_entry_names: list[str] = manifest.get("trace_cache_entry_names", [])
    experiment_name = manifest.get("experiment_name", run_dir_basename)
    source_entries: list[dict[str, Any]] = manifest.get("source_entries", [])

    # Resolve target directories
    output_dir_arg = getattr(args, "output_dir", None)
    trace_cache_arg = getattr(args, "trace_cache_dir", None)

    if output_dir_arg:
        bench_target = Path(output_dir_arg).expanduser().resolve()
    else:
        from mas.lab import paths as _paths

        bench_target = (_paths.benchmark_root() / _default_import_dirname(run_dir_basename, experiment_name)).resolve()

    trace_cache_target = _get_trace_cache_dir(explicit=trace_cache_arg)
    source_target = bench_target / "_repro"
    experiment_yaml_archive_path = manifest.get("experiment_yaml_archive_path")
    if experiment_yaml_archive_path:
        try:
            _safe_manifest_path(
                source_target,
                str(experiment_yaml_archive_path),
                label="experiment_yaml_archive_path",
            )
        except ValueError as exc:
            logger.error("Skipping unsafe manifest path: %s", exc)
            return 1

    # Determine the data root for the demo hint
    from mas.lab import paths as _paths

    data_root = _paths.data_root()

    # Count cached entries BEFORE import
    cached_before = sum(1 for name in tc_entry_names if (trace_cache_target / name).exists())

    print(f"\nImporting benchmark {bench_target.name} from {tarball.name}")
    print(f"  Benchmark dir:  {bench_target}")
    if source_entries:
        print(f"  Source bundle:  {source_target}")
    if has_trace_cache:
        print(f"  Trace-cache:    {trace_cache_target}")
    print()
    print(f"  Before import — cache coverage: {cached_before}/{total_runs} runs available")
    if cached_before == 0 and total_runs > 0:
        print("  (to verify from a fresh environment, run first:)")
        print(f"    export {_paths.MAS_DATA_ROOT_ENV}={data_root}")
        print(f"    mas-lab benchmark show {bench_target}")
    print()

    if dry_run:
        with tarfile.open(tarball, "r:gz") as tar:
            members = [m.name for m in tar.getmembers() if not m.name.endswith(".json") or m.name == "MANIFEST.json"]
            print("  [dry-run — nothing written]")
            print(f"  Archive contains {len(members)} entries")
        return 0

    bench_target.mkdir(parents=True, exist_ok=True)
    trace_cache_target.mkdir(parents=True, exist_ok=True)
    source_target.mkdir(parents=True, exist_ok=True)

    safe_roots = {
        "trace-cache": trace_cache_target,
        "source": source_target / "source",
        "run_dir": bench_target,
    }

    # Extract archive, routing entries to correct destinations
    with tarfile.open(tarball, "r:gz") as tar:
        # Build a quick lookup for trace-cache member names (for hardlink resolution)
        tc_members_in_archive: set[str] = {m.name for m in tar.getmembers() if m.name.startswith("trace-cache/")}
        for member in tar.getmembers():
            name = member.name
            if name == "MANIFEST.json":
                continue
            try:
                if name.startswith("trace-cache/"):
                    rel = name[len("trace-cache/") :]
                    dest = _safe_destination(safe_roots["trace-cache"], rel)
                elif name.startswith("source/"):
                    rel = name[len("source/") :]
                    dest = _safe_destination(safe_roots["source"], rel)
                elif name.startswith(run_dir_basename + "/") or name == run_dir_basename:
                    rel = name[len(run_dir_basename) :].lstrip("/")
                    dest = _safe_destination(safe_roots["run_dir"], rel if rel else ".")
                else:
                    # Unexpected entry — skip
                    continue
            except ValueError as exc:
                logger.error("Skipping unsafe archive member %s: %s", name, exc)
                continue

            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.islnk() or member.issym():
                # The run_dir may contain hardlinks/symlinks pointing to trace-cache
                # entries on the original machine. Rewrite them to the new trace-cache
                # location or extract the referenced content from the archive.
                linkname = member.linkname
                # Strip the run_dir_basename prefix if present (tar hardlink format)
                if linkname.startswith(run_dir_basename + "/"):
                    abs_part = linkname[len(run_dir_basename) + 1 :]
                else:
                    abs_part = linkname
                # A link into the trace cache holds the entry name (``<hash>/<file>`` follows it)
                link_parts = PurePosixPath(abs_part).parts
                entry_at = next((i for i, part in enumerate(link_parts) if part in tc_entry_names), None)
                if entry_at is not None:
                    tc_rel = "/".join(link_parts[entry_at:])
                    new_target = str(trace_cache_target / tc_rel)
                    try:
                        if not Path(new_target).resolve(strict=False).is_relative_to(trace_cache_target.resolve()):
                            raise ValueError("trace-cache target escapes cache root")
                    except ValueError as exc:
                        logger.error(
                            "Skipping unsafe archive link %s -> %s: %s",
                            name,
                            linkname,
                            exc,
                        )
                        continue
                    archive_tc_name = f"trace-cache/{tc_rel}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if archive_tc_name in tc_members_in_archive:
                        # Copy content from the archived trace-cache entry
                        # Unlink dangling symlinks first (e.g. after trace-cache wipe)
                        if dest.is_symlink():
                            dest.unlink()
                        fobj = tar.extractfile(archive_tc_name)
                        if fobj is not None:
                            dest.write_bytes(fobj.read())
                    else:
                        # Rewrite as symlink to new trace-cache location
                        if dest.is_symlink() or dest.exists():
                            dest.unlink(missing_ok=True)
                        dest.symlink_to(os.path.relpath(new_target, dest.parent))
                else:
                    try:
                        _safe_link_target(safe_roots["run_dir"], dest, abs_part)
                    except ValueError as exc:
                        logger.error(
                            "Skipping unsafe archive link %s -> %s: %s",
                            name,
                            linkname,
                            exc,
                        )
                        continue
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                fobj = tar.extractfile(member)
                if fobj is not None:
                    dest.write_bytes(fobj.read())

    # Patch absolute paths in metadata.yaml
    meta_path = bench_target / "metadata.yaml"
    if meta_path.exists():
        import yaml as _yaml

        raw = _yaml.safe_load(meta_path.read_text()) or {}
        old_run_dir = raw.get("run_dir", "")
        if old_run_dir and Path(old_run_dir).is_absolute() and old_run_dir != str(bench_target):
            old_prefix = old_run_dir.rstrip("/")
            new_prefix = str(bench_target).rstrip("/")

            def _repatch(v: str) -> str:
                if v and v.startswith(old_prefix):
                    return new_prefix + v[len(old_prefix) :]
                return v

            for field in ("run_dir", "results_file", "plots_dir"):
                if field in raw:
                    raw[field] = _repatch(raw[field])
            if not experiment_yaml_archive_path and "experiment_yaml_path" in raw:
                raw["experiment_yaml_path"] = _repatch(raw["experiment_yaml_path"])
            logger.debug("Patched metadata.yaml: %s → %s", old_prefix, new_prefix)
        if experiment_yaml_archive_path:
            # the experiment as this bundle carried it, spelled from the run folder
            restored_experiment_yaml = _safe_manifest_path(
                source_target,
                str(experiment_yaml_archive_path),
                label="experiment_yaml_archive_path",
            )
            raw["experiment_yaml_path"] = os.path.relpath(restored_experiment_yaml, bench_target)
        meta_path.write_text(_yaml.dump(raw, default_flow_style=False))

    # The trace_path cells of results.csv are relative to the exporting machine's layout: point them at
    # the trace-cache entries this machine now holds.
    results_csv = bench_target / "results.csv"
    if results_csv.is_file() and tc_entry_names:
        _relocate_trace_paths(results_csv, trace_cache_target, set(tc_entry_names))

    # Each imported run folder is a ref of the entry it names.
    from mas.lab.benchmark.cache.refs import add_ref, entry_of, run_dirs

    for imported in run_dirs(bench_target):
        entry = entry_of(imported, trace_cache_target)
        if entry is not None and entry.is_dir():
            add_ref(imported, entry)

    # Count cached entries AFTER import
    cached_after = sum(1 for name in tc_entry_names if (trace_cache_target / name).exists())

    print(f"✓ Imported benchmark {bench_target.name} → {bench_target}")
    print(f"  After import  — cache coverage: {cached_after}/{total_runs} runs available")
    print()
    print(f"  mas-lab benchmark show {bench_target}")
    return 0
