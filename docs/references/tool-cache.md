<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Tool cache reference

**Packages:** `library-standard/` (`ToolCacheLayer`, `type: layer`; the shared flow and stores in `lib/call_cache`), `runtime/` (the `ToolContract` hooks) · **Schema:** [`infra-tool-cache-params.schema.yaml`](../schemas/runtime/fragments/infra-tool-cache-params.schema.yaml) · **Layer id:** `tool_cache`

The `tool_cache` layer answers a tool call that was already answered with the stored result, so the tool does not run again.
Use it for slow, costly or rate-limited tools that many runs call with the same arguments, and that say their answer is a pure function of those arguments. Example: a hundred runs each ask a ticket tool for ticket `INC-1`; the tool runs once and the other ninety-nine read the answer.

**A tool opts in.** Nothing here decides for the tool whether its answer may be reused: a tool is cached only when its plugin declares a `cache_version`. A tool without one always runs, so adding the layer changes no tool that did not ask for it. Declare the attribute on the tool class (or, for a tool from a server that cannot, narrow the layer with `tools`).

It is the tool-call twin of [`llm_cache`](llm-cache.md). Both are built on one read-through flow (`CallCacheLayer`): the same `allow_read`, `allow_write` and `raise_on_miss` switches, the same `cache_status` tags.

## Manifest

```yaml
apiVersion: infra/v1
kind: InfraMiddleware
metadata:
  name: tool-cache
spec:
  layer: tool_cache
  for: [tool]
  per: all
  params:
    cache_dir: .cache/tool-cache     # relative to this file
    # tools: "*"                     # default: every tool not excluded
    # exclude: [delegate_to_*, send*]  # the default list
    # repeat_note: "You already called {tool} with these arguments ({count} times before)."
    # uncacheable_patterns: ["backend unavailable"]
    # allow_read: true
    # allow_write: true
    # raise_on_miss: false
```

It can sit in the same bundle as `llm_cache`: each layer handles only the call kind it declares.

| Param | Default | Meaning |
| --- | --- | --- |
| `tools` | `"*"` | Narrows the tools that opted in: a list of names, or `"*"` for all of them |
| `exclude` | `delegate_to_*`, `send*` | Name patterns never cached: their results depend on state and side effects. A list you give replaces the default |
| `cache_dir` | none | Content-addressed directory store (recommended) |
| `cache_path` / `path` | none | Single JSON file store (one process at a time) |
| `allow_read` / `allow_write` / `enabled` | `true` | As for `llm_cache` |
| `raise_on_miss` | `false` | Replay only: a call with no stored answer is refused (`CACHE_MISS`) and the tool never runs |
| `uncacheable_patterns` | `[]` | Regexes; a result text matching one is never stored |
| `repeat_note` | none | Words added to a hit that repeats a call the same session already made. A string, or `{template, field}`; the template may use `{tool}` and `{count}` |

## Key

```text
sha256(canonical_json({
  "tool":        <tool name>,
  "spec":        <the running spec's tools entry naming the tool, or null>,
  "arguments":   ToolContract.cache_key(**call_arguments),
  "fingerprint": ToolContract.cache_fingerprint(),
}))
```

`canonical_json` sorts keys and drops insignificant whitespace, so argument order never splits entries.

## Tool hooks (`ToolContract`)

| Hook | Default | Override to |
| --- | --- | --- |
| `cache_key(self, **arguments) -> dict \| None` | the arguments unchanged | replace volatile arguments with their content (a per-run snapshot id with the hash of the snapshot), so equal calls share one entry; return `None` to skip this call |
| `may_cache_result(self, result: str, **arguments) -> bool` | `True` | reject error or transient answers ("backend unavailable") so they are never served later |
| `cache_version: str \| None` (class attribute) | `None` (not cached) | the opt-in. Set it to a version string; bump it only when the meaning of the result changes |
| `cache_fingerprint(self) -> str` | `v:<cache_version>` | rarely overridden |

```python
class QueryTwin(ToolContract):
    cache_version = "3"   # opts in; bumped when the result's meaning changed

    def cache_key(self, **arguments):
        return {"snapshot": self.content_hash(arguments.get("snapshot_id")), "query": arguments.get("query")}

    def may_cache_result(self, result, **arguments):
        return '"error"' not in result
```

The version is part of the key: a result recorded under another version is a miss. A tool with no version, such as one from a tool server that offers no `cache_fingerprint`, is never cached: opting in is the tool author's statement that the answer depends only on the arguments. The hooks are read from the tool object through its provider (`ToolContract` tools, local provider).

## What is stored

- Only successful results. A call that failed (a `failure_code` on the return), a result `may_cache_result` rejects and one matching `uncacheable_patterns` are never written.
- Tools whose `is_destructive()` is `True` are never cached.
- The value is the tool's result text plus the real call's `started_at`, `ended_at` (epoch seconds) and `elapsed_ms`.

## Hits

- The agent sees the stored result unchanged, unless `repeat_note` adds its words.
- The call still counts against the tool budget: the engine checks the ceiling before the layers run.
- A hit's `tool_call_end` has a near-zero duration, `cache_status: hit` and `cache_layer: infra_tool_cache`. Every call the layer keys carries `tool_fingerprint` (`v:<cache_version>`).
- `mas-lab cache tool hits RUN_DIR` lists the calls of a run that have an entry, with the stored original duration.

## Stores

| Param | Layout | Concurrency |
| --- | --- | --- |
| `cache_dir` | `<cache_dir>/<key[:2]>/<key>.json`, one entry per file: `{key, layer, material, created_at, value}` | Atomic writes (`os.replace` of a unique temp file); safe for parallel worker processes |
| `cache_path` | One JSON object `{key: value}` | Rewritten atomically; one process |

## CLI

```bash
mas-lab cache list  STORE [--name NAME]... [--keys]
mas-lab cache clear STORE (--name NAME... | --all) [--dry-run]
mas-lab cache llm  import SOURCE --cache-path FILE [--name MODEL]... [--dry-run]
mas-lab cache tool import SOURCE --cache-dir DIR --agent agent.yaml [--overlay o.yaml]... [--name NAME]... [--assume-version TOOL=V]... [--dry-run]
mas-lab cache tool hits   RUN_DIR --cache-dir DIR --agent agent.yaml [--overlay o.yaml]...
```

`tool import` seeds a cache from the traces of earlier runs (a results tree or a trace directory, compressed or not). It imports a call only when the run completed, the call succeeded by the live rule, the tool's `cache_key` accepts it and the trace's `tool_fingerprint` equals the tool's current version. A call recorded before versions existed is skipped unless `--assume-version TOOL=V` says which version it had. It prints a count per tool and outcome.

## See also

- [Tool scheduler reference](tool-scheduler.md)
- [LLM cache reference](llm-cache.md)
- [Infra manifests](../manifests/infra.md)
- [Tool contract](contracts.md)
