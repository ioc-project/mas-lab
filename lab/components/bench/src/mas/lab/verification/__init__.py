#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""
Contract Verification Framework

This module implements the contract testing framework. It provides executable contracts for:

- Contract 1: Hook Interception Coverage
- Contract 2: Protocol Validation (Schema Enforcement)
- Contract 3: Governance Enforcement (Policy Correctness)

The framework lets a team check that an implementation meets the assumptions its contracts state.

Usage:
    from mas.lab.verification.contracts import ContractLoader, ContractExecutor

    loader = ContractLoader()
    contract = loader.load("path/to/contract.yaml")

    executor = ContractExecutor()
    report = executor.execute_governance_contract(contract, MyHook())
"""

from .contracts.executor import ContractExecutionReport, ContractExecutor
from .contracts.generator import TestGenerator
from .contracts.loader import Contract, ContractLoader, TestCase
from .contracts.reporter import ComplianceReporter

__all__ = [
    "ContractLoader",
    "Contract",
    "TestCase",
    "TestGenerator",
    "ContractExecutor",
    "ContractExecutionReport",
    "ComplianceReporter",
]
