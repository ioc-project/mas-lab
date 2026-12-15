#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Summarizer sub-plugins for ``SummarizingConversation``.

Registry type ``summarizer``. Bound by ``CMFactory`` onto a summarising
context manager — not a standalone spec slot.

- ``llm`` (default): this agent's engine (``summarize_messages``). Optional
  ``params.model`` / ``params.instructions`` override the summary LLM and
  system prompt. Trigger is the history token budget, not this prompt.
  ``params.max_input_tokens`` caps what one summary call sends; unset, the cap
  comes from the summary model's context window when the catalog knows it (see
  ``LlmSummarizer``).
- ``drop``: discard older turns; keep ``keep_turns`` verbatim.
"""

from __future__ import annotations

import inspect
import json
import logging
import math
from typing import Any

from mas.runtime.aio import settle
from mas.runtime.contracts.content_types import text_of

_log = logging.getLogger(__name__)


_CALL_ARGS_CHARS = 200


def _call_view(call: Any) -> str:
    """``name(arguments)`` of one tool call, the arguments cut short."""
    if not isinstance(call, dict):
        return str(call)[:_CALL_ARGS_CHARS]
    fn = call.get("function") if isinstance(call.get("function"), dict) else call
    name = str(fn.get("name") or "?")
    args = fn.get("arguments", fn.get("args", ""))
    if not isinstance(args, str):
        try:
            args = json.dumps(args, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            args = str(args)
    if len(args) > _CALL_ARGS_CHARS:
        args = args[:_CALL_ARGS_CHARS] + "..."
    return f"{name}({args})"


def _text_view(messages: list[dict[str, Any]]) -> str:
    """Text-only view of a conversation. A summary never carries media.

    The tool calls a message made are shown by name and a short rendering of their arguments.
    """
    lines: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "?")
        body = text_of(msg.get("content"), media="placeholder")
        calls = msg.get("tool_calls")
        if isinstance(calls, list) and calls:
            shown = "; ".join(_call_view(c) for c in calls)
            body = f"{body}\n[tool calls: {shown}]" if body else f"[tool calls: {shown}]"
        lines.append(f"{role}: {body}")
    return "\n".join(lines)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    """Whether callable *fn* accepts keyword argument *name*."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return True
    return name in {p.name for p in params}


_OVERHEAD_TOKENS = 8  # the estimate's per-message cost for the two messages of the call
_NOTE_CHARS = 80  # room for the "left out" note
_MIN_ROOM_CHARS = 40  # below this a history is not worth sending


def derived_input_tokens(model: str | None) -> int | None:
    """What one summary call to ``model`` may send, from the catalog: its window, less the room for its answer and
    the safety margin the context manager keeps. ``None`` when the catalog does not know the window (never a guess)."""
    name = str(model or "").strip()
    if not name or name.lower() in {"any", "default"}:
        return None
    from mas.library.standard.lib.context.history_budget import DEFAULT_CONTEXT_SAFETY_MARGIN_RATIO
    from mas.runtime.engine.llm_model_catalog import default_model_catalog
    from mas.runtime.engine.llm_model_data import known_context_window
    from mas.runtime.spec.schema_defaults_generated import DEFAULT_MODEL_MAX_TOKENS

    window = known_context_window(name)
    if not window:
        return None
    info = default_model_catalog().get(name)
    answer = int(info.max_output_tokens) if info is not None and info.max_output_tokens else DEFAULT_MODEL_MAX_TOKENS
    room = window - answer - math.ceil(window * DEFAULT_CONTEXT_SAFETY_MARGIN_RATIO)
    return room if room >= 1 else None


class SummaryLimitError(Exception):
    """A summary decision that ``on_overflow: error`` turns into a stop instead of a fallback."""


class SummaryInputOverflow(SummaryLimitError):
    """The history is over the summary call's input limit and ``on_overflow`` is ``error``."""


class SummaryUnavailable(SummaryLimitError):
    """No summary could be made (no engine, an empty answer, a failed call) and ``on_overflow`` is ``error``."""


ON_OVERFLOW = ("trim", "error")


def _fit_view(messages: list[dict[str, Any]], instructions: str, max_tokens: int) -> tuple[str, int, bool] | None:
    """``(text, left_out, cut)`` of the newest messages that fit ``max_tokens`` with the instruction (``left_out``
    messages dropped, ``cut`` when the newest alone was cut to its end), or ``None`` for no room."""
    room = (max_tokens - _OVERHEAD_TOKENS) * 4 - len(instructions) - _NOTE_CHARS
    if room < _MIN_ROOM_CHARS:
        return None
    lines = [_text_view([m]) for m in messages]
    if sum(len(line) + 1 for line in lines) <= room + _NOTE_CHARS:
        return "\n".join(lines), 0, False
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    cut = not kept and bool(lines)
    if cut:
        kept.append("..." + lines[-1][-(room - 3) :])
    kept.reverse()
    left_out = len(lines) - len(kept)
    return f"[{left_out} earlier message(s) left out]\n" + "\n".join(kept), left_out, cut


SUMMARIZE_INSTRUCTIONS = (
    "Summarize the following conversation turns concisely, preserving key "
    "facts, decisions, and any identifiers (names, IDs, numbers) a later "
    "turn might need to reference. Write plain prose, not a transcript."
)


class DropSummarizer:
    """Discard older turns. The context manager keeps ``keep_turns`` verbatim."""

    def summarize(self, messages: list[dict[str, Any]]) -> str | None:
        _ = messages
        return None


class LlmSummarizer:
    """Summarize older turns with an LLM.

    Default model is the **summarizer slot**, else **this agent's** live
    engine. Slot chain: Agent ``spec.models[id=summarizer]`` → MAS →
    ``experiment.models.summarizer`` → resolved turn model. ``params.model``
    overrides that default (a ``spec.models[].id`` or a LiteLLM string,
    resolved by ``CMFactory`` before ``bind_engine``). ``instructions``
    overrides the package system prompt. Without ``asummarize_messages`` this
    degrades to drop and logs a warning.

    ``max_input_tokens`` (an integer >= 1) caps the estimated size of the summary call, the instruction included,
    so a long history cannot exceed the summary model's context. Unset, the cap is worked out from the summary
    model: its context window from the catalog, less the room for its answer and the context manager's safety
    margin (``derived_input_tokens``); a model the catalog does not know gets no cap, and the whole history is sent.
    The rule when the history is over it: the oldest messages are left out, the newest kept, and the text says
    how many were left out; a newest message that alone does not fit is cut to its end. A budget with no room
    for the history after the instruction summarizes nothing (answers ``None``, the older turns are dropped)
    and logs a warning.
    """

    def __init__(
        self,
        model: str | None = None,
        instructions: str | None = None,
        max_input_tokens: int | None = None,
        on_overflow: str = "trim",
    ) -> None:
        if on_overflow not in ON_OVERFLOW:
            raise ValueError(f"summarizer on_overflow must be one of {ON_OVERFLOW}, not {on_overflow!r}")
        self.on_overflow = on_overflow
        self._limit_events: list[dict[str, Any]] = []
        self._noted_unknown_model = False
        if max_input_tokens is not None and (
            isinstance(max_input_tokens, bool) or not isinstance(max_input_tokens, int) or max_input_tokens < 1
        ):
            raise ValueError(f"summarizer max_input_tokens must be an integer >= 1, not {max_input_tokens!r}")
        self.max_input_tokens = max_input_tokens
        self._engine: Any | None = None
        self._model_ref = str(model).strip() if model else None
        text = str(instructions).strip() if instructions else ""
        self._instructions = text or None
        self._resolved_model: str | None = None
        self._model_source: str = "agent"
        self._warned_no_engine = False

    @property
    def model(self) -> str | None:
        """Effective summary model (override or engine.model)."""
        if self._resolved_model:
            return self._resolved_model
        engine_model = getattr(self._engine, "model", None)
        return str(engine_model).strip() if engine_model else self._model_ref

    def pop_limit_events(self) -> list[dict[str, Any]]:
        """The limit decisions made since the last call; the caller emits each one."""
        events, self._limit_events = self._limit_events, []
        return events

    @property
    def model_source(self) -> str:
        return self._model_source

    @property
    def instructions(self) -> str:
        """System prompt for the summary call (override or package default)."""
        return self._instructions or SUMMARIZE_INSTRUCTIONS

    def bind_engine(
        self,
        engine: Any | None,
        *,
        model: str | None = None,
        model_source: str | None = None,
    ) -> None:
        self._engine = engine
        if model:
            self._resolved_model = str(model).strip() or None
        elif self._resolved_model is None:
            engine_model = getattr(engine, "model", None)
            self._resolved_model = str(engine_model).strip() if engine_model else self._model_ref
        if model_source:
            self._model_source = model_source
        elif self._model_ref:
            self._model_source = "override"
        engine_model = getattr(engine, "model", None)
        _log.info(
            "summarizer llm: model=%s source=%s agent_model=%s instructions=%s",
            self.model or "(none)",
            self._model_source,
            engine_model or "(none)",
            "override" if self._instructions else "default",
        )

    def _limited_view(self, messages: list[dict[str, Any]], whole: str) -> str | None:
        """What the call sends: the whole view, or the newest part that fits the input limit. Every decision the
        limit makes (a trim, a drop, no cap for an unknown model) is recorded as an event; ``on_overflow: error``
        raises :class:`SummaryInputOverflow` instead of trimming or dropping."""
        from mas.runtime.engine.llm_output_limits import estimate_prompt_tokens

        source = "explicit"
        limit = self.max_input_tokens
        if limit is None:
            source = "derived"
            limit = derived_input_tokens(self.model)
        if limit is None:
            if not self._noted_unknown_model:
                self._noted_unknown_model = True
                self._limit_events.append(
                    {
                        "limit": "summary_input_tokens",
                        "source": "derived",
                        "limit_value": None,
                        "model": self.model,
                        "action": "no_cap_unknown_model",
                    }
                )
                _log.warning(
                    "summarizer: model %r is not in the catalog, so the summary call has no input cap; "
                    "set max_input_tokens to bound it",
                    self.model,
                )
            return whole
        fitted = _fit_view(messages, self.instructions, limit)
        if fitted is not None and fitted[1] == 0 and not fitted[2]:
            return fitted[0]
        estimated = estimate_prompt_tokens(
            [{"role": "system", "content": self.instructions}, {"role": "user", "content": whole}]
        )
        event = {
            "limit": "summary_input_tokens",
            "source": source,
            "limit_value": limit,
            "estimated_tokens": estimated,
            "model": self.model,
            "left_out": len(messages) if fitted is None else fitted[1],
            "action": "drop" if fitted is None else "trim",
        }
        if self.on_overflow == "error":
            window = ""
            if source == "derived":
                from mas.runtime.engine.llm_model_data import known_context_window

                window = f", window {known_context_window(self.model)}"
            raise SummaryInputOverflow(
                f"summary call is about {estimated} tokens, over its input limit of {limit} "
                f"({source}, model {self.model or 'unknown'}{window}); on_overflow is error"
            )
        self._limit_events.append(event)
        if fitted is None:
            _log.warning(
                "summarizer input limit %s leaves no room for the history after the instruction; "
                "older turns will be dropped",
                limit,
            )
            return None
        return fitted[0]

    def _unavailable(self, reason: str) -> None:
        """No summary can be made: record it (every time), or stop when ``on_overflow`` is ``error``."""
        if self.on_overflow == "error":
            raise SummaryUnavailable(f"no summary: {reason} (model {self.model or 'unknown'}); on_overflow is error")
        self._limit_events.append(
            {"limit": "summary_unavailable", "action": "drop", "reason": reason, "model": self.model}
        )
        return None

    async def summarize(self, messages: list[dict[str, Any]]) -> str | None:
        engine = self._engine
        fn = (
            getattr(engine, "asummarize_messages", None) or getattr(engine, "summarize_messages", None)
            if engine is not None
            else None
        )
        if not callable(fn):
            if not self._warned_no_engine:
                _log.warning(
                    "summarizer llm has no engine.asummarize_messages; "
                    "older turns will be dropped. Bind the agent engine or set summarizer: drop."
                )
                self._warned_no_engine = True
            return self._unavailable("no engine")
        view = _text_view(messages)
        view = self._limited_view(messages, view)
        if view is None:
            return None
        prompt = [
            {"role": "system", "content": self.instructions},
            {"role": "user", "content": view},
        ]
        text: Any
        override = self._resolved_model
        if override and _accepts_kwarg(fn, "model"):
            text = await settle(fn(prompt, model=override))
        else:
            text = await settle(fn(prompt))
        stripped = text.strip() if isinstance(text, str) else ""
        if not stripped:
            return self._unavailable("the model returned no summary text")
        return stripped
