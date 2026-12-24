<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# library-skill-catalog

Known public skill sources for MAS Lab. GitHub directories, static HTTP
indexes, and MCP servers are protocols in `library-ioa`. This package records
how those sources are reached and ships site adapters that are not an open
standard.

Community catalogs surveyed for a documented, machine-readable interface:

| Source | What it is | How to consume it |
| --- | --- | --- |
| A GitHub `skills/` tree | Folders with `SKILL.md` | `protocol: github` |
| A static `index.json` host | Name, version, digest, URL | `protocol: http-index` |
| An MCP server with skills | SEP-2640 methods | `protocol: mcp` |
| skills-library.com | JSON at `/api/skills.json` | `protocol: skills-library` (this package) |
| mcpmarket.com | HTML / markdown pages | No adapter; host a static `index.json` |
| OpenSkills | Search-first MCP tools | `protocol: mcp` |

The skills-library adapter is tested against a recorded JSON fixture, never
the live site.

See `docs/references/artifact-source.md` in this repository.
