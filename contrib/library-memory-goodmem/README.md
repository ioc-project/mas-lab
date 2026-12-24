# library-memory-goodmem

[GoodMem](https://goodmem.ai) as a MAS Lab memory backend. It lives outside the core: nothing about GoodMem is in
`library-standard`, the runtime or the root lock file. This package is also a worked example of a backend that is a
separate distribution (the in-core example is the SQLite backend; the guide for authors is
[Memory backends](../../docs/design/memory.md)).

## Use it

```bash
uv pip install -e contrib/library-memory-goodmem
mas-ctl secrets set goodmem          # the GoodMem API key
```

The agent says what it remembers (it does not name GoodMem):

```yaml
spec:
  memory:
    facts:
      context: {top_k: 3}
      tools: {search: recall_facts, store: remember_fact}
```

The Flavour says where. The row names the plugin (`goodmem`, or its URN `mas.mem.goodmem`) and gives the service URL,
`http://` for a local service or `https://` for a remote one:

```yaml
spec:
  bind:
    memory:
      facts:
        plugin: goodmem
        url: https://goodmem.example.com
        space_id: 02922ba9-2708-48f4-8762-559f88442f1c   # an existing space with an embedder
        secret: {secret: goodmem}
```

A Flavour is the only thing that changes between a SQLite run and a GoodMem run.

## Set up a GoodMem to try it

You need a GoodMem server, an embedder and a space. No account is needed for a self-hosted server. GoodMem also offers a
managed [cloud](https://cloud.goodmem.ai); its sign-up and pricing are not covered here. The steps below follow the
[GoodMem docs](https://docs.goodmem.ai/docs/how-to/install/); they are not tested by this package.

1. **Install the server** (needs Docker):

   ```bash
   curl -s https://get.goodmem.ai | bash
   ```

   The installer asks for a database password and prints the server URL and an API key starting with `gm_`. It prints
   the key once. To see it again: `goodmem profile current --show-api-key`.

   A default install serves HTTPS with a self-signed certificate. Give the row `ca_file`, the path of that
   certificate (or of the authority that signed it; the installer keeps its files under
   `~/.goodmem/installs/local-docker/<profile>/`, where to look for it is not tested here), and write the address as `https://localhost:8080`. The server is
   always verified against it; there is no setting that turns verification off. To use plain HTTP on a local machine
   instead, install with `--tls-disabled` and write `http://localhost:8080`.
2. **Store the key** where MAS Lab reads secrets, never in a file of the project:

   ```bash
   mas-ctl secrets set goodmem          # paste the gm_ key
   ```
3. **Create an embedder.** GoodMem turns text into vectors with an embedding model that you register. Either a hosted
   one (needs that provider's key) or a model server you run yourself (vLLM, TEI or llama.cpp; no key). For OpenAI:

   ```bash
   export GOODMEM_CRED_API_KEY=sk-...   # your OpenAI key, kept out of the shell history
   goodmem embedder create --display-name "OpenAI Small" --provider-type OPENAI \
     --endpoint-url "https://api.openai.com/v1" --model-identifier "text-embedding-3-small" --dimensionality 1536
   ```

   It prints an embedder id. For a model server of your own, see
   [Endpoint registration](https://docs.goodmem.ai/docs/how-to/endpoint-registration/).
4. **Create an empty space** with that embedder, and keep its id (use a space of your own for each example or lab run):

   ```bash
   goodmem space create --name "mas-lab-try" --embedder-id EMBEDDER_ID
   ```

   The `ID:` it prints is the `space_id` of the Flavour row. The row is `plugin: goodmem`, the server URL
   (`http://localhost:8080`, or `https://HOST`), that `space_id` and the `secret`.

## Examples and lab

- [`examples/`](examples) has five small agents and Flavours: tools, prompt, seeds, two stores, shared space.
- [`labs/goodmem.lab`](labs/goodmem.lab) compares SQLite and GoodMem on the same agent, through tools and through the
  prompt. It is self-contained and lives here, so nothing in the core labs or libraries depends on GoodMem.

## Behaviour

- Writes wait until GoodMem has indexed the memory, so a search right after a seed finds it.
- A seed or write with a `key` keeps that key (stored as the `mas_key` metadata). Replaying the same seed is a no-op;
  a seed whose content changed is an error, so use a fresh space when you change seed content. The model's own store
  tool is different: writing a key again replaces the memory and moves its version on, as the memory contract says.
  A seed replayed after the agent rewrote that key leaves the agent's version in place.
- The `forget` tool deletes one memory by its key (or by the UUID a keyless write was given). A memory of another
  agent, another named memory, or another space is never deleted; deleting a key that is not there answers
  `deleted: false`.
- GoodMem has no update call, so a rewrite deletes the old memory and creates the new one. If the create fails, the old
  one is put back and the error is raised; if that fails too, the error says the fact was lost.
- Agents and memories can share a space: ids, writes and searches are scoped by agent and memory name
  (`mas_agent`, `mas_memory` metadata). One space per memory is still the simplest setup. A space written by an older, unscoped
  version is not read by a scoped one: use a fresh space.
  A search in a shared space asks GoodMem for more chunks (up to 1000) while other agents' chunks fill the answer, and says
  `has_more` when it had to stop looking. It assumes the service returns as many chunks as asked for when it has them.
- `ca_file` (HTTPS only) names a PEM file for a service that signs with its own certificate. It is checked, never skipped.
- The row's address is `http(s)://HOST[:PORT]` only (`goodmem://` and `goodmems://` are short forms of the same, with no `plugin:` line): no user, path or query (the key goes in `secret`). `mas_version`,
  `mas_agent` and `mas_memory` are kept by the memory and cannot be set in a write's metadata.
- Search returns chunks in GoodMem's order, each with the key of its memory and the relevance score. It asks for one chunk more than the limit, to say in `has_more` that the limit cut the answer.
- Metadata comes back with the types it was written with. GoodMem keeps every number as a double, so the exact values
  are also kept as JSON text in a `mas_metadata` field that the memory reads back; a memory written without it is read
  as GoodMem returns it. The version is always a whole number.
- GoodMem answers a search with the nearest chunks however far they are: there is no relevance cutoff, so a search for
  something that is not stored still returns the closest items, with their score. A search with nothing to search for
  (empty, blank, or only control characters) answers with no items and does not ask the service.
- A failure (HTTP 403, an indexing failure) is raised and reaches the agent as a memory error, not an empty result.

## Check it

```bash
uv pip install -e "contrib/library-memory-goodmem[dev]"
python -m pytest contrib/library-memory-goodmem/tests   # includes the memory conformance kit, on a fake GoodMem service
```
