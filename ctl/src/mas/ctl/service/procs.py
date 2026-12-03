#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Process helpers of the service engine: process groups, leftover checks, loopback ports, log tails."""

from __future__ import annotations

import hashlib
import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path

from mas.runtime.secrets import child_env


def safe_scope(scope: str) -> str:
    """A scope key becomes a directory: no ``..``, no absolute path, no odd characters."""
    parts = []
    for part in str(scope).split("/"):
        clean = re.sub(r"[^A-Za-z0-9_.-]", "_", part)
        if clean in {"", ".", ".."}:
            clean = "_" + clean.replace(".", "_")
        parts.append(clean)
    safe = "/".join(parts)
    if safe != scope:
        safe += "-" + hashlib.sha1(scope.encode("utf-8")).hexdigest()[:8]
    return safe


def command_digest(command: tuple[str, ...]) -> str:
    blob = "\0".join(command).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(sock.getsockname()[1])


def stop_group(pgid: int | None, grace_s: float, *, proc: subprocess.Popen[bytes] | None = None) -> bool:
    """SIGTERM the group, wait ``grace_s``, then SIGKILL. True when it had to be forced."""
    if pgid is None or pgid <= 1 or pgid == os.getpgrp():
        return False  # never signal our own group, init, or "every process"
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        _reap(proc)
        return False
    deadline = time.monotonic() + max(0.05, grace_s)
    while time.monotonic() < deadline:
        if proc is not None:
            proc.poll()  # reap our child so the group can disappear
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            _reap(proc)  # the group is gone once its leader dies, which may be before we collect it
            return False
        except PermissionError:
            break
        time.sleep(0.005)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        _reap(proc)  # the group is only our dying child (macOS answers EPERM for it): collect it
        return False
    if proc is not None:
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
    return True


def _reap(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is not None:
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


def log_tail(path: Path | None, limit: int = 400) -> str:
    if path is None or not path.is_file():
        return ""
    try:
        text = path.read_bytes()[-limit:].decode("utf-8", "replace").strip()
    except OSError:
        return ""
    return f": {text}" if text else ""


def same_command(current: list[str], recorded: tuple[str, ...]) -> bool:
    """Is the live process the one we recorded?

    ``ps`` shows the resolved program (``python3`` becomes the interpreter path) and may split
    an argument that contains spaces, so argv[0] is ignored when there are arguments and the
    remaining tokens are compared as a joined string (equality, not a suffix). A
    single-argument command matches by basename, so ``sha256sum`` is not ``sh``.
    """
    if not recorded or not current:
        return False
    if len(recorded) == 1:
        return Path(current[0]).name == Path(recorded[0]).name
    return " ".join(current[1:]) == " ".join(recorded[1:])


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def decode_cmdline(raw: bytes) -> list[str]:
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def command_of(pid: int) -> list[str]:
    cmdline = Path(f"/proc/{pid}/cmdline")
    if cmdline.is_file():
        return decode_cmdline(cmdline.read_bytes())
    try:
        result = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, env=child_env()
        )
        if result.returncode == 0:
            return result.stdout.strip().split()
    except OSError:
        return []
    return []


def compose_down(project: str, grace_s: float = 2.0) -> bool:
    """Take a compose project down by name (its containers carry the project label, no file needed).
    True when docker did it; False when docker is missing or refused."""
    try:
        done = subprocess.run(
            ["docker", "compose", "-p", project, "down", "-t", str(int(max(1, grace_s)))],
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=grace_s + 60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0
