<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A memory row can name its backend with `plugin:` (the plugin's name or URN), like every other plugin, instead of leaving the URL scheme to choose it. With `plugin:` the `url` is optional and is read by the plugin; `acme://...` stays as the short form. An unknown name lists the installed memory plugins, and a name two plugins answer to is refused.
