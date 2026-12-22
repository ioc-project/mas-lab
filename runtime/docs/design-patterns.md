<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Design patterns

Reasoning patterns (ReAct, chain-of-thought, plan/execute, tree-of-thoughts, and others) are
**runtime plugins** registered in `library-standard` and selected from agent manifests or
**overlays** (`kind: Overlay`).

## Enable via overlay

An overlay selects the pattern for one agent of a MAS (`type` is a plugin alias or URN, `config` is
passed to the plugin):

```yaml
apiVersion: mas/v1
kind: Overlay
metadata:
  name: react-moderator
spec:
  target:
    kind: MAS
  patch:
    agents:
      moderator:
        design_pattern:
          type: react
          config:
            max_steps: 10
```

Apply it with `mas-ctl chat mas.yaml --overlay react-moderator.yaml` (or `run-mas`). Working examples are in
`library-samples/overlays/` (`react-moderator.yaml`, `cot-moderator.yaml`, `reflection-moderator.yaml`).

## Plugin implementations

Design-pattern plugins ship in `library-standard`, under
`library-standard/src/mas/library/standard/plugins/design_patterns/` (`react.py`, `cot.py`, `plan_execute.py`,
`tree_of_thoughts.py`, `introspection.py`, `single_pass.py`, ...). Each implements the Mealy
design-pattern contract (`runtime/src/mas/runtime/machines/design_pattern/protocol.py`) and composes with
governance and observability on the kernel envelope path. `mas-ctl registry list` shows the registered patterns.

### Writing a pattern

A pattern implements `decide(turn) -> (data, decision)` (`machines/design_pattern/decision.py`). `turn` carries the
pattern's own `data` (a plain dict that is checkpointed), the run ledger, the config and why it is asked (`cause`).
`decide` returns the new data (never change the old one) and one decision: `Answer`, `CallModel`, `CallTool`,
`CallTools`, `CallMemory`, `CallTransport` or `Wait`. It never calls the model, a tool or the operator and never
touches the kernel state: the kernel carries the decision out, so governance, the ledger, the waits and the telemetry
are the same for every pattern. Override `start(turn, event)` and `steer(turn, event)` to prepare the data for a turn
or a steer, `sent(data, receipt)` to learn which call ids a `CallTools` got, and set `EVALUATED` to the peer event
the kernel applies after a result.

The first API (a pattern that overrides `handle_event` and moves the kernel state itself) is deprecated for one
release: it still runs, with a warning once per class.

Integration tests: `runtime/tests/integration/test_design_pattern_plugins_integration.py`.

## Formal model

The design-pattern automaton \(M_{dp}\) is one factor in the runtime product. See
[automaton-product-model.md](automaton-product-model.md).

## Tutorials

- [Building an agent](../../docs/tutorials/01-building-an-agent/README.md)
- [Creating a MAS](../../docs/tutorials/02-creating-a-mas/README.md)

## Related

- [production-path.md](production-path.md) — supported execution path
- [plugin-and-tool-authoring.md](plugin-and-tool-authoring.md) — writing plugins
- [contracts-reference.md](contracts-reference.md) — contract families
