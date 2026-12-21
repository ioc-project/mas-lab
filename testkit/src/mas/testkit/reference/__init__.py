#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Reference plugins of the kit: small plugins that declare the optional features of a contract and hold every
invariant of it. A feature that no shipped plugin declares would leave its invariants running on nothing; each kit lists
its reference plugins (`references` in its catalogue entry) so `certify-all` certifies them with the registered ones."""
