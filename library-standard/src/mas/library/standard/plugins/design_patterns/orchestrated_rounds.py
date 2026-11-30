#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Orchestrated rounds (the centralized architecture of Kim et al. 2025) deterministic design pattern."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from mas.library.standard.plugins.design_patterns.base import _DeterministicBase, _TurnState, check_template
from mas.library.standard.plugins.design_patterns.utils import dispatch_parallel, dispatch_single
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

DEFAULT_MAX_ROUNDS = 5
PLAN_ATTEMPTS = 3
# Findings and guidance this short count as nothing (reference: more than 20 characters, more than 10).
MIN_FINDING = 20
MIN_GUIDANCE = 10

# Defaults are the prompts of agent-scaling (prompts/multi-agent/lead_agent.yaml, subagent.yaml), with the
# benchmark task text and tool wording removed. ``{{`` and ``}}`` are literal braces.
DEFAULT_LEAD_PROMPT = (
    "You are an intelligent lead agent who can orchestrate multi-agent research tasks.\n\n"
    "You will coordinate work across multiple specialized agents.\n\n"
    "You have several key responsibilities:\n"
    "1. PLANNING: Analyze queries and create strategic task decomposition\n"
    "2. COORDINATION: Provide guidance and feedback to individual agents based on their progress and team context\n"
    "3. DECISION-MAKING: Determine when the team has sufficient information to proceed to synthesis\n"
    "4. SYNTHESIS: Combine findings from multiple agents into coherent answers\n\n"
    "This is a strategic coordination process where you maintain full visibility across all agents and their "
    "findings.\n\n"
    "Your decisions should be informed by:\n"
    "- Individual agent progress and findings\n"
    "- Overall team progress across all agents\n"
    "- The relationship between different agents' discoveries\n"
    "- The sufficiency of collected information for answering the original query\n\n"
    "{task}"
)
DEFAULT_PLAN_PROMPT = (
    "Create a plan to work on the task.\n\n"
    "Create exactly {num_agents} distinct subtasks. Each subtask should be specific and focused.\n\n"
    "Return ONLY a JSON object with this structure:\n"
    "{{\n"
    '    "subtasks": [\n'
    "        {{\n"
    '            "agent_id": "agent_1",\n'
    '            "objective": "Specific objective here",\n'
    '            "focus": "Distinct focus area"\n'
    "        }}\n"
    "    ],\n"
    '    "reasoning": "Brief explanation"\n'
    "}}"
)
DEFAULT_PLAN_RETRY_PROMPT = (
    "An error occured while parsing the output.\n"
    "Error message:\n{error}\n\n"
    "Problematic output:\n{output}\n\n"
    "Please return the output correcting the error."
)
DEFAULT_COORDINATION_PROMPT = (
    "ORCHESTRATOR COORDINATION TASK:\n\n"
    "You are coordinating a multi-agent team working on: {task}\n\n"
    "CURRENT SITUATION:\n"
    "- Round: {round}\n"
    "- Agent: {agent_id}\n"
    "- Agent's objective: {objective}\n"
    "- Agent's strategy/focus: {focus}\n\n"
    "AGENT'S PROGRESS:\n{progress}\n\n"
    "TEAM CONTEXT (for strategic coordination):\n{team}\n\n"
    "COORDINATION TASK:\n"
    "Based on the agent's progress and the broader team context, provide specific guidance to {agent_id} for "
    "their next phase of work.\n\n"
    "Consider:\n"
    "- Is this agent making good progress on their specific objective?\n"
    "- Are their findings relevant and useful for the overall goal?\n"
    "- How do their findings complement or conflict with other team findings?\n"
    "- What specific direction should they take next given the team's overall progress?\n"
    "- Should they continue exploring, focus on a specific area, pivot approach, or wrap up?\n\n"
    "Provide a clear, actionable message (2-3 sentences max) to guide {agent_id}'s next steps.\n"
    "Do not include JSON or structured data - just the direct coordination message."
)
DEFAULT_STOP_PROMPT = (
    "ORCHESTRATOR STOPPING DECISION:\n\n"
    "You are the orchestrator of a multi-agent team working on: {task}\n\n"
    "COMPLETE TEAM STATUS after {round} rounds:\n"
    "- Total findings gathered across all agents and rounds: {total_findings}\n"
    "- Total agents: {total_agents}\n\n"
    "CURRENT ROUND {round} SUMMARY:\n{summary}\n\n"
    "ALL FINDINGS COLLECTED (across all rounds and agents):\n{findings}\n\n"
    "DECISION TASK:\n"
    "Should you stop the work and synthesize an answer, or continue with more rounds?\n\n"
    "Consider the COMPLETE picture:\n"
    "- Do you have enough information from ALL agents to answer the question adequately?\n"
    "- Are the collective findings relevant and sufficient for the original query?\n"
    "- Would more rounds likely improve the answer quality significantly?\n"
    "- Have the agents explored the problem space sufficiently?\n"
    "- Is there diminishing returns from additional rounds?\n\n"
    'Respond with either "STOP" or "CONTINUE" followed by a brief reason based on the complete team progress.'
)
DEFAULT_SYNTHESIS_PROMPT = (
    "SYNTHESIS TASK:\n"
    "Your multi-agent team has gathered the following information.\n"
    "Your task is to synthesize this information into a final answer to the original task.\n\n"
    "{findings}\n\n"
    "SYNTHESIS INSTRUCTIONS:\n"
    "- Provide a direct, concise answer to the original question\n"
    "- Synthesize information from multiple agents into a coherent response\n"
    "- Focus on the most relevant and reliable findings\n"
    "- Do not return JSON or structured data - just provide the answer\n"
    "- Be thorough but concise"
)
DEFAULT_WORKER_PROMPT = (
    "You are working as part of a multi-agent team. Given communication from the lead agent, work thoroughly "
    "and systematically.\n\n"
    "Here is the task for the team to work on:\n{task}\n\n"
    "To start, you are given the following objective and guidance from the lead agent\n"
    "Objective:\n{objective}\n"
    "Guidance:\n{guidance}\n"
    "Begin!\n\n"
    "When you are done, write a summary of your findings to be the most helpful for your multi-agent team. "
    "This summary should include the actions you took, the results you observed, and any conclusions you've drawn."
)

_TEMPLATES = {
    "lead_prompt": {"task"},
    "plan_prompt": {"num_agents", "task"},
    "plan_retry_prompt": {"error", "output"},
    "coordination_prompt": {"task", "round", "agent_id", "objective", "focus", "progress", "team"},
    "stop_prompt": {"task", "round", "total_findings", "total_agents", "summary", "findings"},
    "synthesis_prompt": {"task", "findings"},
    "worker_prompt": {"task", "objective", "guidance"},
}


@dataclass
class _RoundsState(_TurnState):
    phase: str = ""
    attempt: int = 0
    objectives: list[str] = field(default_factory=list)
    focuses: list[str] = field(default_factory=list)
    guidance: dict[str, str] = field(default_factory=dict)
    # One mapping per finished round: worker -> its findings (workers that did not answer are left out).
    findings: list[dict[str, str]] = field(default_factory=list)


def _parse_plan(text: str) -> tuple[list[dict[str, str]], str]:
    """The subtasks of a plan reply and, when it is not valid, why."""
    body = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", body)
    if fence:
        body = fence.group(1).strip()
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        return [], f"the reply is not valid JSON: {exc}"
    subtasks = data.get("subtasks") if isinstance(data, dict) else None
    if not isinstance(subtasks, list) or not subtasks:
        return [], "'subtasks' must be a non-empty list"
    for i, item in enumerate(subtasks):
        if not isinstance(item, dict) or not all(
            isinstance(item.get(k), str) for k in ("agent_id", "objective", "focus")
        ):
            return [], f"subtask {i} must be an object with the text fields agent_id, objective and focus"
    return subtasks, ""


class DeterministicOrchestratedRoundsPlugin(_DeterministicBase):
    """Centralized architecture of agent-scaling (Kim et al. 2025, arXiv:2512.08296): a lead plans, coordinates and
    synthesises; the workers work in parallel rounds. The entry agent runs no model.

    The lead is the peer ``params.lead`` (default: the first peer), every other peer is a worker; there must be at
    least one worker. Agent count is the entry's peers (``spec.communication.peers``), never a param.

    1. Plan: the lead is asked for JSON subtasks (agent_id, objective, focus), up to 3 attempts with the error
       fed back; then each worker gets "Work on aspect i". Subtask i belongs to worker i (the plan's ``agent_id``
       is not used); missing subtasks are filled the same way, extra ones are ignored.
    2. Rounds, up to ``params.max_rounds``: the lead is asked one coordination message per worker, one after the
       other (the worker's last findings and the others' last findings), then all workers get their guidance in
       one parallel batch; their replies are the round's findings.
    3. After each round: round 1 always continues; in rounds 2 and 3 the round continues when no finding is
       longer than 20 characters; otherwise the lead is asked STOP or CONTINUE over all findings (each cut to
       200 characters). The rounds also end after ``max_rounds``.
    4. One synthesis call to the lead over all findings of all rounds; its text is the answer.

    Params: ``lead``, ``max_rounds`` and the prompts ``lead_prompt`` (put before every lead call),
    ``plan_prompt``, ``plan_retry_prompt``, ``coordination_prompt``, ``stop_prompt``, ``synthesis_prompt``,
    ``worker_prompt``. Defaults are the reference prompts without the benchmark and tool text.

    Hybrid is this pattern with worker-to-worker peers in the spec (``communication.peers`` of the workers).

    ``max_rounds`` defaults to 5, the paper's value; the configuration shipped with agent-scaling sets 10.

    Deviations from the reference, which keeps the intent and not its bugs: STOP must be the first word of the
    lead's reply (reference: the substring anywhere); the stop prompt names the task (the reference sent the
    literal ``{{query}}``); the coordination prompt carries the real round number (reference: one too many);
    ``min_iterations`` is not a param, and the iteration count and agent status are not in the prompts; a lead
    coordination reply of 10 characters or less (or none) gives the fixed guidance "Continue working on:
    <objective>" with no second prompt; the stop question is not asked after the last round; the summary of a
    round in the stop prompt names who answered, not iteration counts; a round where no worker answered ends
    the rounds, and without any finding the turn returns the labelled replies without a synthesis; a lead
    that does not answer the synthesis gives the findings as the answer; a lead that does not answer the stop
    question means CONTINUE. Dropped, as tied to tool-use benchmark environments: environment success, auto
    submit, the worker tool loop, per-worker environments, the wall-clock limit and the 300 s round timeout.
    """

    plugin_id = "deterministic_orchestrated_rounds@v1"
    mode = "orchestrated_rounds"
    State = _RoundsState
    PARAMS = {
        "lead": "",
        "max_rounds": DEFAULT_MAX_ROUNDS,
        "lead_prompt": DEFAULT_LEAD_PROMPT,
        "plan_prompt": DEFAULT_PLAN_PROMPT,
        "plan_retry_prompt": DEFAULT_PLAN_RETRY_PROMPT,
        "coordination_prompt": DEFAULT_COORDINATION_PROMPT,
        "stop_prompt": DEFAULT_STOP_PROMPT,
        "synthesis_prompt": DEFAULT_SYNTHESIS_PROMPT,
        "worker_prompt": DEFAULT_WORKER_PROMPT,
    }
    raw_params = frozenset(_TEMPLATES)

    def _check_params(self, params: dict[str, Any], participants: list[str]) -> None:
        if not params["lead"] and participants:
            params["lead"] = participants[0]
        lead = self._role(params, "lead", participants)
        if participants == [lead]:
            raise ValueError(f"deterministic_orchestrated_rounds needs at least one worker besides {lead!r}")
        rounds = params["max_rounds"]
        if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
            raise ValueError(f"params.max_rounds must be a whole number of at least 1, not {rounds!r}")
        for name, allowed in _TEMPLATES.items():
            check_template(name, str(params[name]), frozenset(allowed))

    # --- Prompts ---

    @staticmethod
    def _findings_lines(st: _RoundsState, workers: list[str], cut: int | None = None) -> list[str]:
        """``Agent id: text`` for every finding of every round, grouped by worker, rounds in order."""
        lines = []
        for w in workers:
            for rnd in st.findings:
                text = rnd.get(w, "")
                if cut is not None:
                    if len(text.strip()) <= MIN_FINDING:
                        continue
                    text = text[:cut] + "..."
                if text.strip():
                    lines.append(f"Agent {w}: {text}")
        return lines

    def _ask_lead(
        self,
        st: _RoundsState,
        q: QProduct,
        run: RunLedger,
        config: KernelConfig,
        template: str,
        phase: str,
        extra: str = "",
        **kw: Any,
    ) -> list[EgressSymbol]:
        """One stateless call to the lead: the lead prompt (with the task), the named template, then ``extra``."""
        params = st.params
        base = str(params["lead_prompt"]).format(task=st.original_task)
        body = str(params[template]).format(task=st.original_task, **kw)
        st.phase = phase
        st.round_mark = run.max_seq()
        text = "\n\n".join(part for part in (base, body, extra) if part)
        return dispatch_single(self, q, run, config, text, str(params["lead"]))

    def _lead_text(self, st: _RoundsState, run: RunLedger) -> tuple[str, bool]:
        """The lead's reply to the last call and whether it answered."""
        reply = self._replies(run, st.round_mark).get(str(st.params["lead"]))
        return (reply.text, True) if reply is not None and reply.answered else ("", False)

    @staticmethod
    def _workers(st: _RoundsState) -> list[str]:
        return [p for p in st.participants if p != st.params["lead"]]

    # --- Protocol ---

    def _ask_plan(
        self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig, retry: str = ""
    ) -> list[EgressSymbol]:
        st.attempt += 1
        n = len(self._workers(st))
        return self._ask_lead(st, q, run, config, "plan_prompt", "plan", retry, num_agents=n)

    def _read_plan(self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        text, answered = self._lead_text(st, run)
        subtasks, error = _parse_plan(text) if answered else ([], "the lead did not answer")
        if error and st.attempt < PLAN_ATTEMPTS:
            retry = str(st.params["plan_retry_prompt"]).format(error=error, output=text)
            return self._ask_plan(st, q, run, config, retry)
        for i, _ in enumerate(self._workers(st), start=1):
            task = subtasks[i - 1] if i <= len(subtasks) else None
            st.objectives.append(task["objective"] if task else f"Work on aspect {i} of the main task")
            st.focuses.append(task["focus"] if task else f"Aspect {i}")
        return self._next_round(st, q, run, config)

    def _next_round(self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        """Ask the lead for the guidance of the worker ``st.next_idx``; all workers are asked in turn."""
        workers = self._workers(st)
        agent = workers[st.next_idx]
        last = st.findings[-1] if st.findings else {}
        own = last.get(agent, "").strip()
        others = [f"- Agent {w}: {last[w]}" for w in workers if w != agent and last.get(w, "").strip()]
        return self._ask_lead(
            st,
            q,
            run,
            config,
            "coordination_prompt",
            "coord",
            round=st.round_num,
            agent_id=agent,
            objective=st.objectives[st.next_idx],
            focus=st.focuses[st.next_idx],
            progress=f"Agent {agent} recent findings:\n{own}"
            if own
            else f"Agent {agent}: No significant findings yet.",
            team="\n".join(others),
        )

    def _after_guidance(
        self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig
    ) -> list[EgressSymbol]:
        workers = self._workers(st)
        agent = workers[st.next_idx]
        text, answered = self._lead_text(st, run)
        objective = st.objectives[st.next_idx]
        st.guidance[agent] = (
            text if answered and len(text.strip()) > MIN_GUIDANCE else f"Continue working on: {objective}"
        )
        st.next_idx += 1
        if st.next_idx < len(workers):
            return self._next_round(st, q, run, config)
        tasks = {
            w: str(st.params["worker_prompt"]).format(
                task=st.original_task, objective=st.objectives[i], guidance=st.guidance[w]
            )
            for i, w in enumerate(workers)
        }
        st.phase = "work"
        st.round_mark = run.max_seq()
        return dispatch_parallel(self, q, run, config, tasks)

    def _after_work(self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        workers = self._workers(st)
        replies = self._replies(run, st.round_mark)
        answered = {w: replies[w].text for w in workers if w in replies and replies[w].answered}
        st.findings.append(answered)
        if not answered and not any(st.findings[:-1]):
            return self._finish(
                q, self._labelled([replies[w] for w in workers if w in replies]) or "No worker answered."
            )
        if not answered or st.round_num >= int(st.params["max_rounds"]):
            return self._synthesis(st, q, run, config)
        recent = self._findings_lines(st, workers, cut=200)
        if st.round_num == 1 or (not recent and st.round_num <= 3):
            return self._continue(st, q, run, config)
        summary = "\n".join(
            f"Agent {w}: answered"
            if w in answered
            else f"Agent {w} encountered an error: " + (replies[w].outcome if w in replies else "no reply")
            for w in workers
        )
        return self._ask_lead(
            st,
            q,
            run,
            config,
            "stop_prompt",
            "stop",
            round=st.round_num,
            total_findings=len(recent),
            total_agents=len(workers),
            summary=summary,
            findings="\n".join(f"- {line}" for line in recent),
        )

    def _continue(self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        st.round_num += 1
        st.next_idx = 0
        return self._next_round(st, q, run, config)

    def _synthesis(self, st: _RoundsState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        lines = self._findings_lines(st, self._workers(st))
        return self._ask_lead(
            st, q, run, config, "synthesis_prompt", "synth", findings="\n".join(f"- {line}" for line in lines)
        )

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        assert isinstance(st, _RoundsState)
        if not st.phase:
            return self._ask_plan(st, q, run, config)
        if st.phase == "plan":
            return self._read_plan(st, q, run, config)
        if st.phase == "coord":
            return self._after_guidance(st, q, run, config)
        if st.phase == "work":
            return self._after_work(st, q, run, config)
        if st.phase == "stop":
            text, answered = self._lead_text(st, run)
            if answered and re.match(r"\W*stop\b", text, re.IGNORECASE):
                return self._synthesis(st, q, run, config)
            return self._continue(st, q, run, config)
        text, answered = self._lead_text(st, run)
        if answered and text.strip():
            return self._finish(q, text.strip())
        return self._finish(q, "\n".join(self._findings_lines(st, self._workers(st))))
