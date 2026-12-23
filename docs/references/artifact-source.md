<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Artifact source

A *remote library* is an infra-declared catalog of skills, prompts, or other
named file trees. The runtime never talks to GitHub, HTTP, or MCP itself. It
calls a small contract; a plugin named in infra implements the protocol.

This page freezes that contract, the selector grammar, the cache, and the
lock. Protocol plugins (GitHub, a static HTTP index, MCP, later a search
registry) compose against it. Adding a source must not change a format, and
the reverse.

Terms used here:

- **Library** — one named source in an `ArtifactLibraryRegistry` infra file.
- **Entry** — one named artifact the library can resolve (`pdf-tools`).
- **Selector** — which version of that entry (`1.2.0`, `latest`, `sha256:…`).
- **Bundle** — the unpacked file tree of a resolved entry.
- **Digest** — `sha256` of the sorted `(path, file digest, executable bit)`
  list of that tree. The digest is the identity; a version string is a label.

Local skills on disk are unchanged. A workspace with no
`ArtifactLibraryRegistry` imports none of this code, writes no cache or lock,
and makes no network call.

## Split of concerns

| Piece | Owns | Lives in |
|-------|------|----------|
| Contract, selectors, errors, path safety, bundle digest, compose | Policy, kind-agnostic | `mas.runtime.catalog` |
| HTTP pin, private-host, same-origin | Transport | `http` layer (`library-ioa`), `pin: true` on catalog rows |
| Cache store, lock file, pull, `mas-ctl library`, validate states | Control plane | `mas.ctl.library` |
| How to reach a source (`list` / `resolve` / `fetch` / `changed`) | `catalog_source` plugin | protocol package (`library-ioa`); sugar is `[http, protocol]` |
| What a fetched tree is | `artifact_format` plugin | format owner (`library-skills` for Agent Skills) |
| How bytes become a tree | `bundle_codec` plugin | `library-ioa` (`tree`, `tar-gz`, `zip`) |
| Whether to trust the bytes | `artifact_verifier` plugin | `library-ioa` (`digest`; later signature plugins) |
| Catalog of known public skill sites | Site-specific adapters only | `library-skill-catalog` |

Plugins never import each other. A source that needs a format asks the
registry by name or media type. Shared helpers (path rules, size caps, the
safe extractor, the digest) live in `mas.runtime.catalog` and every plugin
calls them.

A library row composes the four plugin types by name:

```yaml
protocol: github          # catalog_source
format: agent-skill       # artifact_format; default inferred from kind
codec: tree               # bundle_codec; default inferred from the fetch
verify: [digest]          # artifact_verifier list
```

`kind` is an open string. This release uses `skill` and `prompt`. Later
sources add more kinds without a runtime change.

## Runtime contract

About a hundred lines. No I/O of its own. Module:
`mas.runtime.catalog.contract`.

```text
list(kind, query=None, cursor=None, limit=None)
    -> ListPage(entries, next_cursor)

resolve(kind, name, selector)
    -> Resolved(name, kind, version, digest, files, etag?)

fetch(resolved, path) -> bytes     # streamed, size-capped
changed(resolved) -> bool          # cheap: etag / HEAD / tag lookup
```

`list` is search-first and paged. `query` is passed to the source (a registry
may hold thousands of entries; search-first protocols must not be forced to
enumerate). `cursor` / `next_cursor` are opaque strings the source minted.
`limit` is a caller cap on this page. Enumerating everything is the fallback
for a source that cannot search, and then only up to `limit`. A source that
cannot list raises `Unsupported` (same idea as `ModelListingUnsupported` for
model discovery).

### Types

`Trust` is carried, never interpreted, by the runtime. The plugin sets it.

| Field | Values | Meaning |
|-------|--------|---------|
| `level` | `verified` \| `unverified` \| `none` | Whether the source attested the bytes. |
| `evidence` | open string (`digest`, `signature`, `badge`, `none`) | How. A badge relayed by a registry is a claim, not a proof. |

`EntryInfo`:

| Field | Type | Notes |
|-------|------|-------|
| `name` | str | Directory / catalog name. |
| `kind` | str | Open string (`skill`, `prompt`, …). |
| `versions` | tuple[str, …] | Labels the source publishes. Empty when identity is digest-only. |
| `latest` | str | The version `latest` would pick, or `""`. |
| `description` | str | Shown to the model; length-capped like a local skill. |
| `digest` | str \| None | Bundle digest when the source publishes one. |
| `trust` | `Trust` | Default `level=none`, `evidence=none`. |
| `uri` | str \| None | Protocol address when names are not unique (MCP skill URI). |

`Resolved`:

| Field | Type | Notes |
|-------|------|-------|
| `name`, `kind`, `version` | str | Version is a label; digest is identity. |
| `digest` | str | Always `sha256:<hex>`, computed locally. When the source also sent a digest, it must match. |
| `files` | tuple of `(path, size, digest, executable)` | Sorted by path. Paths are relative, normalised, and already path-safe. |
| `etag` | str \| None | For `changed()`. |
| `source_id` | str | Infra library `id`. |
| `selector` | str | The selector that produced this resolve. |

`fetch` returns the raw bytes of one path in that manifest. It does not
unpack a codec; the caller (cache pull) asks the `bundle_codec` plugin for a
tree, then `fetch`es missing files, or the codec unpacks an archive through
the shared extractor.

### Errors

| Error | When |
|-------|------|
| `NotFound` | Unknown name, or the selector matches nothing. |
| `Unsupported` | The protocol cannot list or cannot serve this kind. |
| `Unavailable` | Network, timeout, rate limit, or the source is down. |
| `DigestMismatch` | Source digest ≠ local digest, or an immutable selector's bytes moved. |

Messages name the library id, the ref, and the fix. They never include a
token, a header, or a file body.

### Listing cache

Copied from model discovery and the tool-list cache:

- One listing per `(library id, kind, query, cursor)` per process.
- Failure is best effort: log once, keep going.
- `refresh.cache_ttl_ms` `0` disables. Omit uses the source's `ttlMs` when it
  sends one, else the library's `refresh.ttl`.
- `cache_scope: private` keys the listing by caller. Use it when the catalog
  differs by user. A private listing with no caller is not stored.
- `changed()` true, a `list_changed` notification, or an explicit invalidate
  drops the listing.

A lab run resolves and pulls **before** a session starts. `activate_skill` and
`read_skill_file` read the cache, never the network. A lock present on a run
never refreshes mid-run.

## Selector grammar

A spec ref is a string. The same string is valid as a list item, as an
overlay `$op.add` value, and as `mas-ctl library pull REF`.

```text
[@source/]name[@selector]
```

Examples: `@team-skills/pdf-tools@1.2.0`, `pdf-tools@latest`,
`pdf-tools@^1.2`, `pdf-tools@sha256:ab12…`, `@team-skills/pdf-tools@main`.

| Form | Meaning |
|------|---------|
| `name` | Local roots first (today's resolver, same order and messages). Then libraries in infra order, selector `latest` (or the locked version when a lock exists). |
| `@source/name` | That infra library id. Selector `latest` / locked, as above. |
| `name@selector` / `@source/name@selector` | Explicit selector. |

A leading `@` always starts a source id. The selector is the substring after
the **last** `@` that is not the source sigil. `pdf-tools@1.2.0` is name
`pdf-tools`, selector `1.2.0`. `@team-skills/pdf-tools@1.2.0` is source
`team-skills`, name `pdf-tools`, selector `1.2.0`. A source id may not
contain `/` except as the separator before the name.

### Selector values

Parsed by `mas.runtime.catalog.selector`. Plugins call the helper; they do
not reimplement ranges.

| Selector | Matches |
|----------|---------|
| `latest` | Highest non-prerelease the source lists. Prereleases only when the selector asks (`latest-prerelease`) or every listed version is a prerelease. When the source has no versions, `latest` means "the newest the source says" (digest identity). |
| `1.2.0` | Exact version string. |
| `^1.2` / `~1.2` | Compatible / tilde range on SemVer labels. No match → `NotFound`. |
| `main`, `v1` | Tag or branch the protocol understands (GitHub). |
| `sha256:<hex>` | Immutable. The hex is 64 lowercase hex digits. A source that rewrites the bytes for this selector is `DigestMismatch`. |

No selector in the ref means `latest` on an ad-hoc run, and the locked
version when `mas.lock.yaml` has that ref.

Unknown source, empty selector (`@@`), a range that matches nothing, or a
kind the library does not offer: a plain validation error that names the
library, the ref, and the fix.

`spec.skills` stays a string list (or an overlay `$op` object of strings).
The same grammar is accepted on `spec.prompts` for prompt artifacts. Object
forms such as `{name, path}` are not added.

## Infra: `ArtifactLibraryRegistry`

```yaml
apiVersion: infra/v1
kind: ArtifactLibraryRegistry
metadata: {name: skill-libraries}
spec:
  libraries:
    - id: team-skills
      protocol: github
      kinds: [skill]
      url: https://github.com/acme/agent-skills
      path: skills
      ref: main
      auth: {secret: {name: github-ro, key: token, prefix: "Bearer "}}
      discovery: true
      entries: ["*"]
      format: agent-skill
      codec: tree
      verify: [digest]
      refresh:
        mode: ttl
        ttl: 6h
        stale_if_error: true
      cache: {dir: null, max_bytes: 50MiB}
      trust:
        allow_scripts: false
        require_digest: true
        max_file_bytes: 1MiB
        allow_unverified: false
    - id: docs-mcp-skills
      protocol: mcp
      tool_server: localhost-mcp-tools
      kinds: [skill, prompt]
      refresh: {mode: on-change}
```

Connection details live once. An `mcp` library points at a
`ToolServerRegistry` `id`; it does not copy URL or headers. A
`skills` / `prompts` block on a tool-server row is rejected.

| `refresh.mode` | Meaning |
|----------------|---------|
| `always` | Check on every session start. |
| `ttl` | Trust the cache until `ttl`, then check. Default for `github` and `http-index` (`ttl: 1h`). |
| `never` | Use the cache; fetch only when missing. `--offline` forces this. |
| `on-change` | Protocol signal (`list_changed`, ETag). Default for `mcp`. |

`cache_ttl_ms` `0` on a listing disables the process listing cache. It is the
same word as on `ToolServerRegistry`. `cache_scope: private` keys that
listing by caller.

Leave `trust.require_digest` on (the default) and pin each skill as
`@source/name@sha256:<hex>` in production. `mas-ctl validate` reports a remote
skill that is not locked.

## Cache

Directory (resolved by `mas-ctl`, passed in as config; plugins take explicit
paths and never read an environment variable):

```text
$XDG_CACHE_HOME/mas/artifacts/<library-id>/<kind>/<name>/<digest>/
```

Rules:

- Content-addressed and immutable. Mode `0700`.
- Atomic write: temp directory plus `rename`. A crash leaves no partial tree.
- Concurrent pulls of the same digest are safe: writers take a per-digest
  lock; the second writer finds the complete tree and discards its copy.
  A complete dest is never deleted to make room for a rename.
- Size cap with LRU eviction. A bundle pinned by a running session or by the
  lock is not evicted.
- Digest is verified on every fetch and on every read from cache. A mismatch
  deletes the entry and fails closed (`DigestMismatch`).
- Cache paths never include a token or a host header.

Bundle digest: `sha256` over the sorted `(path, file digest, executable)`
list, always computed locally. When the source publishes a digest, it must
match.

## Lock

File `mas.lock.yaml` beside the project workspace (`config.yaml` found by
walking from the current directory, stopping at `.git`). If no project
workspace is found, the file is written in the current directory. It is
never written next to the user config (`$XDG_CONFIG_HOME/mas/config.yaml`),
even though workspace discovery falls back there for other settings.

```yaml
apiVersion: mas/v1
kind: ArtifactLock
artifacts:
  - source: team-skills
    kind: skill
    name: pdf-tools
    selector: latest
    version: "1.2.0"
    digest: sha256:ab12…
    fetched_at: 2026-11-30T10:00:00Z
```

A lab run requires the lock to be satisfiable offline from the cache. The
digest of every resolved skill (and prompt) enters the **run hash** (the
trace-cache key) so a changed skill is a new run, never a silent cache hit.
The same tuple `(library, name, version, digest)` is recorded on the session
and in run events so a resumed session reuses the same bytes even if
`latest` moved.

`mas-ctl library update` re-resolves `latest` / ranges, prints a diff
(version, digest, changed files, description), and rewrites the lock.
`--dry-run` prints and does not write. The lock file is written atomically
and is not corrupted by two `mas-ctl` processes.

## `mas-ctl library`

Generic commands live here. Protocol-specific `build` / `serve` / `check`
live on the protocol CLI (`mas-github`, `mas-http-index`, `mas-mcp`), which
is a thin wrapper over the same plugin.

| Command | What it does |
|---------|--------------|
| `library ls [--source ID] [--kind skill\|prompt] [--query Q]` | List. Uses discovery. |
| `library pull [REF…\|--all]` | Download into the cache, write the lock. |
| `library update [REF…] [--dry-run]` | Re-resolve `latest` / ranges, show a diff, rewrite the lock. |
| `library outdated` | Exit non-zero when upstream moved (`changed()`, cheap). |
| `library show REF` | Metadata, files, digest, trust flags. |

`mas-ctl validate` reports, per skill or prompt: `locked`, `unlocked`,
`updated-upstream`, `digest-mismatch`, `unreachable (using cache)`. Warnings
by default; `--strict` makes `updated-upstream` and `unlocked` errors. It
does not hit the network unless `--check-updates` is given or the library's
refresh mode says to. `--offline` forces `refresh.mode: never`.

## Security

Remote skills are untrusted instruction text. Controls: digest pin,
`entries` allow-list, `trust.allow_scripts: false` (default),
`run_skill_script` refused on a remote skill unless the library opts in,
`mas-ctl library show` / `update` to review a diff.

Non-negotiable, each with a test:

- Path safety: reject `..`, absolute paths, symlinks leaving the tree, drive
  letters, NUL, over-long names; one normalised path per file; no case-fold
  collisions.
- Size caps: per file, per bundle, file count, list size, pagination depth;
  streamed reads; request timeouts.
- Frontmatter `name` must equal the directory / entry name and the catalog
  entry; mismatch = not loaded.
- Only `http(s)`. Redirects to another scheme are blocked. Redirects to a
  private network are blocked unless the library is declared local. A host
  that does not resolve is treated as private (fail closed). Credentials
  are not sent to a different host after a redirect. Catalog rows set
  `pin: true` on the same `http` layer MCP tools already use, so DNS is
  recorded at request time and a private host needs `trust.local`. Tool
  servers leave pin off, so an in-cluster MCP URL stays allowed. An
  http-index or skills-library file URL must stay on the index host.
  GitHub resolve refuses a file over `trust.max_file_bytes` from the tree
  size, before download.
- Optional `trust.allow_sources` (URL hosts) and `trust.allow_publishers`
  (plugin-set publisher, e.g. a GitHub owner) refuse a resolve outside the
  list.
- Tokens only via `SecretRef`. Never logged, never in cache paths, never in
  events or the lock.
- Catalog descriptions shown to the model use the same length cap as local
  skills. Nothing is flagged trusted by default.

## Observability

Tokens, headers, and file bodies never appear in logs, exceptions, the
lock, or cache paths. This branch does not emit a separate catalog event
stream; a later change can add value-free records (library id, ref,
version, digest, cache hit or miss) without changing the contract.

## Composition for a new source

A search-first registry (query, cursor, cap, `trust` on each entry) is a
`catalog_source` plugin. It implements `list` / `resolve` / `fetch` /
`changed` and sets `trust`. `protocol: github` (or `http-index`) plus a
url is sugar for pinned `[http]` under the source, the same runtime stack
MCP tools use; identity and later durable execution wrap that `http`
layer. The source does not parse `SKILL.md`, unpack tar, or write the
cache. Those stay in the format, codec, verifier, ctl pull, and shared
policy modules above.

## Related

- [Infra manifests](../manifests/infra.md)
- [Agent `spec.skills`](../manifests/agent.md)
- [ToolServerRegistry](tool-server-registry.md) (listing cache vocabulary)
- [Agent Skills](../standards/agent-skills.md)
- [Hardening](hardening.md)
