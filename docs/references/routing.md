<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Routing: names, routes, failover

This page describes how a call finds its provider and what happens when that provider fails. It covers models, tools and agents alike. Read it to understand why a call went where it went, to set up failover, or to write a provider that can be routed.

## The problem

A name an agent uses (`gpt-4o`, `web-search`, `ops`) can be served by several providers: an endpoint listed in a manifest, one that was found by asking it, a local default. When one of them fails, the call may go to another, but only if that is safe. Routing answers two questions in one place: which providers serve this name, in what order, and may a failed call go on.

## The pipeline

Three plugins and four layers do it. A call goes down from the outside in:

```
call (llm:<model> | tool:<name> | peer:<id>)
  shared breaker        per: all, priority 95   counts one failure per call, under the name
  fallback              per: all, priority 90   sends a failed call to the next route
  route stage           the leaf of the shared stack: asks the route table, tries the first route not yet tried
    route A: retry (80) -> leaf breaker (60) -> provider
    route B: retry (80) -> leaf breaker (60) -> provider
```

A failure travels the other way, and meets them in this order:

1. **Retry** on the route repeats the same call on the same provider, while the failure is `transient` and the budget lasts. When it gives up it raises `RetryExhausted`, which keeps the class and code of the last failure.
2. **Fallback** takes what the route raised (`RouteFailed`: the route id, the cause, and whether the request left) and, if the failure class is one it moves on (`transient` and `unavailable` by default), asks the route stage again with that route skipped. `max_routes` caps the routes tried (default 3), `deadline_s` is one deadline across them. When none is left it raises `RoutesExhausted` (or `NoRoute` when the name has no route at all).
3. **The shared breaker** sees the call once, after the fallback has finished, and counts it under its logical name (`llm:gpt-4o`). After `failure_threshold` such calls it opens: the next calls end at once with `CIRCUIT_OPEN`, no route is asked. After `reset_timeout_s` it lets one call through as the probe; a success closes it. A breaker on a leaf (`per: destination`, priority 60) does the same for one route only, and the fallback goes past it.

The layers are steps of the infra pipeline. Nothing here is on unless a step names it, except what each registry always does: a call goes to the best route of its name, and its failure is the failure of the call.

```yaml
pipeline:
  - {layer: fallback, per: all, for: [llm, tool, send], params: {max_routes: 3}}
  - {layer: circuit_breaker, per: all, for: [llm], params: {failure_threshold: 3, reset_timeout_s: 30}}
```

### Order is checked

A breaker placed `per: all` defaults to priority 95, above the fallback's 90. Under the fallback it would count each route the call tries and, once open, end the call before another route could run, so a pipeline that gives it a priority under the fallback is refused: when the engine is built, and by `mas-ctl validate` (`pipeline for llm: layer 'circuit_breaker' placed per: all must sit above 'fallback'`). A layer declares such a rule with `shared_above` (and a default for the shared copy with `shared_priority`) on its class.

### May a failed call go on?

A fallback moves a call only when running it on another route cannot do harm: the call is idempotent (a model call is; a tool or send says so in its spec or with a fixed `message_id`), or the failure says the request never left (`sent` is false: a refused connection, an unresolvable host, an open circuit). A tool or a send that may have run is never run on a second route. That rule is the layer's alone; no provider repeats it.

## Where routes come from

Every provider **claims** names, and each claim has a priority:

| Claim | Priority | Where it comes from |
|---|---|---|
| explicit | 100 | a name listed in a manifest: `models.allowed` and `models.served` of a leaf, a tool server's `tools` list, an Application row and its `links` |
| discovered | 50 | a name a scan of a `*` claim found: the models an endpoint reports, the tools a server advertises, the agents a peer link serves |
| local | 0 | the in-process default: a leaf with no `allowed` list, local tools, local agents |

A listing may set its own `priority`. The `route_table` plugin sorts the routes of a name by priority; **two providers at one priority are an error** (`RouteConflict`), with the message each registry always used (`model 'x' is claimed by two llm_provider plugins`, `tool 'x' is claimed explicitly by both ...`, `agent 'x' has two routes`). `mas-ctl validate` builds the same table from the manifest and reports the tie before a run.

## Discovery

The `provider_directory` plugin holds what each provider serves. Explicit lists come from the manifest; a `*` claim is asked for: `models.allowed: "*"` asks the endpoint for its models, a `*` tool server for its tools, `spec.agency.discover_peers: true` asks each peer link for the agents it serves. One scan per provider, each within `timeout_s` (default 10); a provider that fails keeps what it last reported (`on_failure: keep_last`) or loses it (`drop`).

The directory keeps a **snapshot** (`snapshot()`, `snapshot_key()`: the sha256 of the bytes) and restores one (`restore()`) without asking any provider. `cache: true` (or a folder) keeps the last scan in the workspace, `.mas/cache/routing`, so a start with the provider down begins from it; delete the folder to clear it. `refresh_s` makes `due()` true on a timer, and `probe()` asks the providers that can answer a health check and marks a down one `ok=False`, keeping its names.

After a refresh the route table is built again. A registry that is already built reads what discovery learned on its next call and swaps in the new table whole (`LLMProviderRegistry.watch_claims`, `ToolProviderRegistry.refresh_routes`): a call in flight finishes on the table it started with, and a refresh that cannot be built (two providers now tie) leaves the old table serving, with a warning.

## Recording and replay

After a refresh, the host announces the routing state to the run (`RouteState.build`, `announce`): the directory snapshot and the version of the table built from it. The run folder keeps them: `result.json` gets a `routing` record (`snapshot_key`, `route_table_version`, `listings`, `states`) and the blobs are in `routing/`. Each tool and send result carries the route that ran it (`cache_events`: `{layer: route, route, version}`, plus a `fallback` stamp per route that failed), and the tool journal result line has `route` and `route_table`.

To replay a run:

```
mas-ctl chat --cache-read-only --replay-run <run folder>
```

restores the recorded snapshot before the providers are built (`mas-ctl serve --cache-read-only --replay-run <run folder>` does the same for a served agent), so no endpoint is asked and each name goes where the run sent it. If the table now builds another version (priorities changed), the replay is refused instead of routing differently. A run that recorded no routing restores nothing.

## Writing a provider that can be routed

A provider (an LLM endpoint, a tool server, an agent link) takes part in routing through three optional things. All are off unless offered, and a provider that offers none still works as it did.

**`listing`**: `async def listing(self) -> Sequence[str]`. The names it serves, asked of the provider itself (the models of an endpoint, the tools of a server, the skills of an agent card, the peers of a link). It is a directory scanner as it is. Raise `ScanUnsupported` when it cannot list; that is not a failure, the claim stays a wildcard. A comm link answers `async def alist_agents(self) -> list[str]` instead for the peer scan, and must not define it when it cannot list.

**`probe`**: `async def probe(self) -> Probe`. A cheap check that never raises: a failure is the answer (`Probe(ok=False, error=...)`). Any answer that proves the service is alive counts as up, including one that refuses the request (a refused key, a `429`); a refused connection, a timeout and a 5xx are down. Send no prompt and run nothing.

**Typed failures**: raise `ClassifiedFailure` (see `mas.runtime.reliability.provider_caps.typed_failure`) with its class (`transient`, `unavailable`, `application`, `fatal`) and `sent`: true when the request may have reached the peer, false when it ended before (a refused connection, a failed lookup, a failed check, a missing key). `sent` is what lets a fallback move a call that must not run twice. Mark your own early refusals with `mark_unsent(exc)`.

A provider that answers errors as values by default (an MCP tool provider returns an error dict, an agent link raises its own error type) switches to typed failures with `typed_errors`, or per call: read `typed_requested()` at the point you handle the failure, as `MCPToolProvider`, `A2AAgentComm` and `SlimAgentComm` do. The route stage runs every call it sends inside `requesting_typed()`, so a provider that honours `typed_requested()` needs no setting for a fallback to work over it, and keeps its own behaviour for every other caller.

```python
from mas.runtime.reliability.provider_caps import Probe, typed_failure, typed_requested

class MyToolProvider:
    typed_errors = False

    async def listing(self):
        return tuple(t["name"] for t in await self._client.list_tools())

    async def probe(self):
        try:
            await self._client.ping()
        except Exception as exc:
            return Probe(ok=False, error=str(exc)[:200])
        return Probe(ok=True)

    async def acall_tool(self, name, arguments, **_):
        try:
            return await self._client.call(name, arguments)
        except Exception as exc:
            if self.typed_errors or typed_requested():
                raise typed_failure(exc) from None
            return {"is_error": True, "result": str(exc)}
```

The conformance kits check the three: `LP-16` to `LP-18` (LLM), `TP-18` to `TP-20` (tool), `AC-24` and `AC-25` (agent comm).

## See also

- [Reliability](reliability.md): retry, breaker and the failure classes.
- [Infra manifests](../manifests/infra.md#routing-models): the model router and failover.
- [Contracts](contracts.md): `route_table`, `provider_directory`, `model_router`.
