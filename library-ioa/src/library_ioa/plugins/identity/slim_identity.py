#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What an identity scheme implements to be the identity of a SLIM app."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any


class SlimIdentity(ABC):
    """An identity scheme that can be the identity of a SLIM app."""

    @abstractmethod
    def slim_identity(self, admit: Callable[[str], bool] | None = None) -> tuple[Any, Any]:
        """A fresh ``(IdentityProvider, IdentityVerifier)`` of slim-bindings, one pair per app.

        ``admit`` says whether a peer's subject may connect (the host builds it from an authorization policy); ``None``
        means the host has no policy, and a scheme that cannot tell who to admit refuses.
        """
