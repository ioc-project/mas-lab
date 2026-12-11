#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Admit ``schedule.parallel_scenarios`` runs at once, always."""

from __future__ import annotations

from mas.library.lab.plugins.admission._gate import GatedAdmission


class FixedAdmission(GatedAdmission):
    plugin_id = "fixed"
