<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# confined — ExecuteSandbox

| Field | Value |
|-------|--------|
| **ID** | `confined@v1` |
| **Alias** | `confined` |
| **Kind** | execute_sandbox |
| **URN** | `mas.execute_sandbox.confined` |
| **Implementation** | `ConfinedSandbox` in `mas.library.standard.plugins.sandbox.confined` |
| **Manifest keys** | Agent `spec.execute_sandbox: confined` or `{plugin: confined, root: ./sandbox}` |

Runs each tool body in a child process that the operating system stops from writing outside `root` (default
`./sandbox`): an absolute path, `..` and a symlink that leads out are refused with `PermissionError`; writes under
`root` work. The body's working directory is `root`, `MAS_EXECUTE_ROOT` names it, and `TMPDIR` is `root/.tmp`
(nothing else is writable: not the system temp directory). It declares `confines_writes = True`, checked by kit
invariant XS-10.

| Where | Backend | Notes |
|---|---|---|
| macOS | Seatbelt (the kernel sandbox behind `sandbox-exec`), applied to the child with a profile that denies `file-write*` outside `root` | Tested. |
| Linux | Landlock (kernel 5.13 or later) on the child | Written to the kernel's documented interface; not exercised on every kernel. `bwrap` is not used: it wraps a new program, and a tool body is a function of this process. |
| Windows, others | none | The sandbox refuses to be created. |

With no backend the constructor raises `SandboxUnavailable` at session start with a message that says so. It never runs
unconfined under this name.

Optional constructor arguments (not reachable from the manifest yet): `timeout_s` (the body's process is killed and
`SandboxTimeout` raised) and `max_memory_bytes` (address-space limit, Linux only; refused on macOS, not ignored). Both
appear in `limits` (an empty dict when none is set) and are checked by XS-13.

Limits, stated plainly:

- Only writes are confined. Reads, the network (`confines_network` is not declared) and signals to other processes are
  not.
- The body runs in a copy of the process: what it changes in memory (module state, objects the host holds) is lost.
  Its result comes back as JSON, never as pickle (the host does not unpickle bytes the confined body controls): a
  tuple arrives as a list, a dict key as a string, and any value JSON cannot encode as its `repr`. An exception comes
  back as its type name and message and is rebuilt only if it is a builtin exception type (or `SandboxUnavailable`,
  `SandboxTimeout`); any other type arrives as a `RuntimeError` that names it. The kit asks XS-01, XS-02 and XS-08
  through a pipe, the exception's type and arguments and a return value instead.
- A timeout kills the body's whole process group; cancelling the awaiting task kills the child too.
- Each call forks the process: it costs more than `workdir`, and a fork from a process with other running threads
  carries their locks into the child.
- A symlink inside `root` that already points out is followed by the kernel's rules, not by this plugin: the write is
  refused because the target is outside `root`.
