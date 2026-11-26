#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Verifier (propose-then-verify) deterministic design pattern."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.base import _DeterministicBase, _TurnState, check_template
from mas.library.standard.plugins.design_patterns.utils import dispatch_single
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

DEFAULT_VERIFY_PROMPT = (
    "Review and verify the proposal below for the task. Check facts, logic, and completeness.\n\n"
    "Task:\n{task}\n\nProposal:\n{proposal}"
)
DEFAULT_RESULT = "Proposal ({proposer}):\n{proposal}\n\nVerification ({verifier}):\n{verdict}"


class DeterministicVerifierPlugin(_DeterministicBase):
    """Propose-then-verify — the proposer answers the task, the verifier checks the proposal.

    Params: ``verifier`` (default: the second peer), ``proposer`` (default: the first peer, or the one other
    peer when ``verifier`` is named; required when there are several others), ``verify_prompt`` (placeholders
    ``{task}``, ``{proposer}``, ``{proposal}``), ``result`` (the answer: ``{proposer}``, ``{proposal}``,
    ``{verifier}``, ``{verdict}``; the default keeps the proposal and the verdict).
    A proposal that is not an answer (failed or refused) is not verified; the turn returns it, labelled.
    """

    plugin_id = "deterministic_verifier@v1"
    mode = "verifier"
    PARAMS = {"verifier": "", "proposer": "", "verify_prompt": DEFAULT_VERIFY_PROMPT, "result": DEFAULT_RESULT}
    raw_params = frozenset({"verify_prompt", "result"})

    def _check_params(self, params: dict, participants: list[str]) -> None:
        if not params["verifier"] and len(participants) > 1:
            params["verifier"], params["proposer"] = participants[1], params["proposer"] or participants[0]
        verifier = self._role(params, "verifier", participants)
        others = [p for p in participants if p != verifier]
        if params["proposer"]:
            proposer = self._role(params, "proposer", participants)
            if proposer == verifier:
                raise ValueError(f"params.proposer and params.verifier are both {verifier!r}")
        elif len(others) != 1:
            raise ValueError(f"params.proposer must name the proposer: the peers besides the verifier are {others}")
        else:
            params["proposer"] = others[0]
        check_template("verify_prompt", str(params["verify_prompt"]), frozenset({"task", "proposer", "proposal"}))
        check_template("result", str(params["result"]), frozenset({"proposer", "proposal", "verifier", "verdict"}))

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        proposer, verifier = str(st.params["proposer"]), str(st.params["verifier"])
        if st.next_idx == 0:
            st.next_idx = 1
            return dispatch_single(self, q, run, config, st.original_task, proposer)
        replies = self._replies(run, st.ledger_mark)
        proposal = replies.get(proposer)
        if proposal is None or not proposal.answered:
            return self._finish(q, self._label(proposal) if proposal else "Verification complete.")
        if st.next_idx == 1:
            st.next_idx = 2
            prompt = str(st.params["verify_prompt"]).format(
                task=st.original_task, proposer=proposer, proposal=proposal.text
            )
            return dispatch_single(self, q, run, config, prompt, verifier)
        verdict = replies.get(verifier)
        if verdict is None or not verdict.answered:
            return self._finish(q, self._labelled([proposal, *([verdict] if verdict else [])]))
        return self._finish(
            q,
            str(st.params["result"]).format(
                proposer=proposer, proposal=proposal.text, verifier=verifier, verdict=verdict.text
            ),
        )
