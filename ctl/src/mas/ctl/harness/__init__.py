#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An agent run by a third-party harness it is attached to: ``bind.agents.<id>.harness``."""


class HarnessError(RuntimeError):
    """A harness could not be bound. The text is for the user and holds no secret."""
