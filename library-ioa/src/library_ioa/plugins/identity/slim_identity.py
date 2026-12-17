#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What an identity scheme implements to be the identity of a SLIM app."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class SlimIdentity(ABC):
    """An identity scheme that can be the identity of a SLIM app."""

    @abstractmethod
    def slim_identity(self) -> tuple[Any, Any]:
        """A fresh ``(IdentityProvider, IdentityVerifier)`` of slim-bindings, one pair per app."""
