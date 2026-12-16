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

A first sandbox for running skill scripts and tool bodies that you do not fully trust, in the spirit of a `chroot`: it
changes where the body may **write**, and nothing else. Each tool body runs in a child process that the operating system
stops from writing outside `root` (default `./sandbox`): an absolute path, `..` and a symlink that leads out are refused with
`PermissionError`; writes under `root` work. The body's working directory is `root`, `MAS_EXECUTE_ROOT` names it, and
`TMPDIR` is `root/.tmp` (nothing else is writable: not the system temp directory). It declares `confines_writes = True`,
checked by kit invariant XS-10.

| Where | Backend | Status |
|---|---|---|
| macOS | Seatbelt (the kernel sandbox behind `sandbox-exec`), applied to the child with a profile that denies `file-write*` outside `root` | Tested: the kit holds all 13 invariants with the options below. |
| Linux | Landlock (kernel 5.13 or later) on the child | **Verified on one kernel.** The write confinement, `deny_read`, `deny_network` and `deny_signals` were run against a real Linux 6.12.122 kernel (aarch64, Landlock ABI 6, Alpine `linux-virt`, booted in QEMU): 13 of 13 checks hold, including the refusal of a write, a read, a listing, a connection and a signal. Not run: other kernels (ABI 1 to 5 are covered by scripted system calls and the refusal of an option an old kernel cannot enforce) and x86_64. A GitHub Linux runner runs the tests too, and they fail there if it offers no backend. `bwrap` is not used: it wraps a new program, and a tool body is a function of this process. |
| Windows, others | none | The sandbox refuses to be created. |

With no backend the constructor raises `SandboxUnavailable` at session start with a message that says so. It never runs
unconfined under this name.

Optional options, given as constructor arguments or in the spec as `execute_sandbox: {plugin: confined, params: {...}}`:

| Argument | What it does | Where |
|---|---|---|
| `timeout_s` | The body's process is killed and `SandboxTimeout` raised. Declared in `limits` (an empty dict when none is set), checked by XS-13. | Everywhere there is a backend. |
| `max_memory_bytes` | Address-space limit of the body. Declared in `limits`, checked by XS-13. | Linux only; refused on macOS, not ignored. |
| `deny_network` | The kernel refuses every network operation of the body. Declares `confines_network`, checked by XS-11. | Seatbelt and Landlock ABI 6: tested. Landlock needs ABI 4 (kernel 6.7); refused below. |
| `deny_signals` | The body may signal only itself. Declares `confines_processes`, checked by XS-12. | Seatbelt and Landlock ABI 6: tested. Landlock needs ABI 6 (kernel 6.12); refused below. |
| `deny_read` | A list of paths: the body cannot read a file or list a directory under them (`root` stays readable, also when it is under one). Declares `confines_reads` and `denied_reads`, checked by XS-14. | Seatbelt and Landlock ABI 6: tested. Landlock grants reading of every other place, found by walking from `/`. |

An option a backend cannot honour raises `SandboxUnavailable`: it is refused, never ignored. Check the plugin with the
options you intend to use (`mas-ctl verify --plugin confined --params '{"timeout_s": 5, "deny_network": true}'`);
a run with none of them skips XS-11 to XS-13 because the sandbox promises nothing there.

Limits, stated plainly:

- A **first** sandbox, not a container. Only writes are confined by default. **Reads are confined only under the paths of `deny_read`**: otherwise the body can read
  any file the host user can, keys and environment of the host included (the environment of the child is the host's). The
  network and signals are open unless `deny_network` / `deny_signals` are given. Memory and CPU are not limited beyond the
  options above. Nothing is isolated from the kernel's attack surface: for that, use a container or a virtual machine.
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

Related work, as pointers and not dependencies: agntcy/shadi (its `shadictl` tool) is a
possible stronger backend (host hardening around the code that runs a skill); OpenEnv
describes environments with `reset`, `step` and `state`, which is closer to what MAS Lab calls a scenario than to this
sandbox. Neither is used or required here.
