#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A missing secret ends a command with one error line, not a traceback."""

from __future__ import annotations

import click
from click.testing import CliRunner
from mas.ctl.cli.errors import SecretErrorGroup
from mas.runtime.secrets import SecretRef
from mas.runtime.secrets.errors import SecretMissing


def test_a_missing_secret_is_one_error_line_and_exit_1() -> None:
    @click.group(cls=SecretErrorGroup)
    def app() -> None:
        pass

    @app.command()
    def go() -> None:
        raise SecretMissing(SecretRef("gateway"), hint="run `mas-ctl secrets set gateway`")

    result = CliRunner().invoke(app, ["go"])
    assert result.exit_code == 1
    assert "secret" in result.output and "mas-ctl secrets set gateway" in result.output
    assert "Traceback" not in result.output


def test_both_command_lines_use_the_group() -> None:
    from mas.ctl.cli.main import app as ctl_app
    from mas.lab.cli import app as lab_app

    assert isinstance(ctl_app, SecretErrorGroup)
    assert isinstance(lab_app, SecretErrorGroup)
