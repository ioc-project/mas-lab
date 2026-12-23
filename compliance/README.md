# Protocol compliance

Protocol-specific compliance workflows live in separate subdirectories:

- [MCP compliance](../library-ioa/compliance/mcp/README.md) — official npm conformance revisions and CI artifacts.
- [A2A compliance](../library-ioa/compliance/a2a/README.md) — deterministic MAS Lab fixture and official A2A TCK.

Install and run each workflow from its own directory. Generated results and
third-party TCK checkouts are ignored and must not be committed.

## Pinned standards

`compliance/pins.yaml` is the single list of external suites and spec
revisions (MCP conformance runner, MCP spec revisions, A2A TCK sha, A2A spec,
the MCP skills extension, Agent Skills). `mcp-conformance.sh` and `pin_tck.py`
read their pin from that file; a command-line or env override still wins.
`scripts/dependency_watch.py` opens one `Standard: <name>` issue when a pin is
behind. A patch-level change on a suite is not reported; a new spec revision
always is.
