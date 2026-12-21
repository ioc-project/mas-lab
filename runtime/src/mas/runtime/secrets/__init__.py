#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Secret contracts. The runtime defines types; stores and generators are plugins. Anything else: its submodule.

What each module is, and why it is here and not in a library:

- ``ref``, ``value``, ``errors``, ``store``, ``generator``: the vocabulary and the two plugin contracts (kinds
  ``secret_store`` and ``secret_generator``). They stay here because ``hostenv``, which every process imports first,
  needs them, and the package ``contracts`` imports the registry.
- ``resolver``: the one point of use of a secret; its cache rule is the table ``secret_cache``.
- ``transport``, ``url``, ``loopback``: where a secret may go (the table ``secret_egress``) and the clients that
  send it.
- ``manifest``: the lint of a loaded document (a walk over a tree of any shape, so not a table).
- ``process``: ``child_env``, the allowlisted environment of a child.
"""

from mas.runtime.secrets.errors import SecretDenied, SecretError, SecretMissing, SecretRefError
from mas.runtime.secrets.generator import SecretGenerator
from mas.runtime.secrets.loopback import is_loopback_host
from mas.runtime.secrets.manifest import check_manifest, load_checked_document, prepare_manifest
from mas.runtime.secrets.process import child_env
from mas.runtime.secrets.ref import SecretRef
from mas.runtime.secrets.resolver import NullResolver, SecretResolver, current_resolver, set_process_resolver
from mas.runtime.secrets.store import SecretStore
from mas.runtime.secrets.transport import check_plain_http
from mas.runtime.secrets.value import SecretValue

__all__ = [
    "NullResolver",
    "SecretDenied",
    "SecretError",
    "SecretGenerator",
    "SecretMissing",
    "SecretRef",
    "SecretRefError",
    "SecretResolver",
    "SecretStore",
    "SecretValue",
    "check_manifest",
    "check_plain_http",
    "child_env",
    "current_resolver",
    "is_loopback_host",
    "load_checked_document",
    "prepare_manifest",
    "set_process_resolver",
]
