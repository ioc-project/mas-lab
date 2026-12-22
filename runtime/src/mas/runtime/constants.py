#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Canonical identifiers and filenames — single source of truth for renames."""

from __future__ import annotations

# Workspace / user YAML config (same basename; different directories via xdg.py).
WORKSPACE_CONFIG_FILENAME = "config.yaml"
CONNECTIONS_CONFIG_FILENAME = "connections.yaml"

# A manifest library's root marker (see mas.library_roots).
LIBRARY_MANIFEST_FILENAME = "library.yaml"

# A lab's root marker (see mas.lab.lab.config.lab_context).
LAB_CONFIG_FILENAME = "lab-config.yaml"

# Kernel backend id (must match component-registry.yaml).
DEFAULT_RUNTIME_ID = "mas-runtime-py"
