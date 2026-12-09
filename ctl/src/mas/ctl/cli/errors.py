#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Command groups that end a missing secret with one error line, not a traceback."""

from __future__ import annotations

import click
from mas.runtime.secrets.errors import SecretError


class SecretErrorGroup(click.Group):
    """A missing or refused secret is a setup step: say which one (its hint says how to set it) and exit 1.

    The message carries the secret's reference, never its value.
    """

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except SecretError as exc:
            raise click.ClickException(str(exc)) from exc
