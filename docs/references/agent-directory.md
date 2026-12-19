# Agent directory

An **agent directory** is a place where agents are listed so that others can find them. Its plugin type is
`agent_directory` and its contract is `mas.ctl.directory.AgentDirectory`. It has two uses, and the contract serves both.

- **Discovery, at run time.** A MAS asks the directory which agents it lists. This is `search`.
- **Registration.** A MAS lists the agents it serves, and takes them off when it stops. This is `publish` and
  `withdraw`.

| Call | Does |
| --- | --- |
| `search(query)` | The agent records that match the query. |
| `publish(record)` | Stores the record and returns its id. |
| `withdraw(id)` | Removes the record. A record that is already gone is not an error. |

A plugin lists what it can do in `capabilities` and refuses the rest with `Unsupported`. It is built with its `params`
and a `reveal` for its secret references, and contacts nothing until the first call. It reads no process environment.
An error carries a short fixed text, never the directory's own text.

## Searching

A query is a mapping with any of these fields. All are optional, and a record must match every field you give.

| Field | Matches |
| --- | --- |
| `name` | the record's name |
| `version` | the record's version |
| `author` | any of the record's authors |
| `skill` | the name of any of the record's skills, such as `natural_language_processing/text_completion` |
| `domain` | the name of any of the record's domains, such as `technology/software` |

A value is **exact** unless it holds `*`, `?` or `[...]`, which make it a glob (`chair*` matches `chair` and
`chairman`; `chair` matches only `chair`). An empty query matches every record, up to the plugin's `limit`. A field
that is not in the table, or a value that is not a non-empty string, is refused.

Each result is the record as a dict (OASF 1.1.0), plus an `id`. `name`, `version`, `authors`, `skills` and `domains`
are always there. When the record says where the agent is served, the result also has `a2a`, with the agent's `url`
and its `card`:

```python
from mas.ctl.directory import open_directory

directory = open_directory("agntcy-dir", {"server_address": "dir.example.org:443"}, reveal)
for agent in directory.search({"skill": "natural_language_processing/*", "author": "team@example.org"}):
    print(agent["id"], agent["name"], agent["version"], agent.get("a2a", {}).get("url"))
```

## Listing a MAS while it runs

The `directory-register` [lifecycle hook](lifecycle-hooks.md) lists each served agent: on `agent.opened` it builds an
OASF 1.1.0 record (name, MAS version and description, the A2A url, the served agent card, and the `authors`, `skills`
and `domains` the row gives). It first searches for the records an earlier run of the same name, version and author
left, withdraws the ones that match exactly, and then publishes the new record. On `agent.closed` it withdraws the
record. A process that is killed cannot withdraw; the next start replaces the record.

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: directory}
spec:
  hooks:
    - id: register
      plugin: directory-register
      on_error: fail
      params:
        directory:                      # the params of the agntcy-dir plugin
          server_address: dir.example.org:443
          auth_mode: oidc
          auth_token: {secret: directory-token}
        authors: [team@example.org]
        skills: [{name: natural_language_processing/text_completion, id: 10201}]
```

`mas-ctl validate` checks that the MAS has a version and that `directory` fits the plugin's parameters. With
`dry_run: true` the hook builds and logs the record and calls nothing.

## The AGNTCY Directory

`agntcy-dir` is the plugin for the AGNTCY Directory. It wraps the official Python client `agntcy-dir`, an optional
dependency (`pip install 'mas-lab-library-ioa[directory]' --extra-index-url https://buf.build/gen/python`).

## Conformance

`mas-ctl verify --plugin agent_directory <plugin>` runs the kit (DR-01 to DR-11). DR-08 to DR-11 check what a working
directory does: a published record is found with its id, a query matches one, none or many records, a withdrawn
record is gone, and a bad query is refused. They run on a directory in memory that the plugin gives through a class
method `kit_stand_in()`; a plugin without it has them reported as skipped.

Not verified: any call against a real Directory server.
