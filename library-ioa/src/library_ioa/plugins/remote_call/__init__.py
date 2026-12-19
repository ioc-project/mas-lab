#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""remote_call: one JSON request and one JSON answer to a remote contract, over a transport chosen by url scheme."""

from library_ioa.plugins.remote_call.layer import RemoteCallLayer, RemoteError
from library_ioa.plugins.remote_call.transports import register_local, transport_for, unregister_local

__all__ = ["RemoteCallLayer", "RemoteError", "register_local", "transport_for", "unregister_local"]
