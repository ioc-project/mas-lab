#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Rebuild ``llm-model-data.json``: the prompt-cache facts and the context window of every model, from three sources.

Not imported by the runtime: the weekly ``Model data`` workflow runs it, or you do. It reads the LiteLLM price table,
the models.dev ``api.json`` and our own ``llm-model-facts.yaml``, and writes one file the standard library loads.

Who wins, field by field: our facts, then LiteLLM, then models.dev (which only adds the models LiteLLM lacks).
``--check`` prints nothing and exits 1 when the file would change. ``--from-litellm`` / ``--from-modelsdev`` read a
saved copy instead of the network. LiteLLM and models.dev are MIT; their notices are in NOTICE.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_DIR = REPO_ROOT / "library-standard" / "src" / "mas" / "library" / "standard" / "lib" / "llm" / "data"
DATA_PATH = SPEC_DIR / "llm-model-data.json"
FACTS_PATH = SPEC_DIR / "llm-model-facts.yaml"
LITELLM_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
MODELSDEV_URL = "https://models.dev/api.json"
MODES = ("chat", "responses")
# models.dev names the vendor, not the host; these are the ones whose cache works as a LiteLLM provider's does
MODELSDEV_PROVIDERS = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google": "gemini",
    "google-vertex": "vertex_ai",
    "amazon-bedrock": "bedrock",
    "azure": "azure",
}
_REGION = re.compile(r"^(?:us|eu|apac|jp|au|ca|global|us-gov)\.")


def fetch(url: str) -> bytes:
    # models.dev answers 403 to the default Python user agent.
    request = urllib.request.Request(url, headers={"User-Agent": "mas-lab-model-data-sync"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - fixed https urls above
        return response.read()


def per_million(cost: Any) -> float | None:
    """A price per token as a price per million tokens; ``None`` when absent."""
    if not isinstance(cost, (int, float)) or isinstance(cost, bool):
        return None
    return round(float(cost) * 1_000_000, 6)


def bare_id(name: str) -> str:
    """A model id without its provider prefix or its cross-region prefix."""
    return _REGION.sub("", name.split("/")[-1])


def _window(value: Any) -> int | None:
    """A context window from a source: a whole number of tokens above zero, else ``None``."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _facts(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return ((raw.get("spec") or {}).get("prompt_cache")) or {}


def _entry(raw: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any] | None:
    """The facts of one LiteLLM entry (cache and context window), or ``None`` when it says nothing of either."""
    read = per_million(raw.get("cache_read_input_token_cost"))
    write = per_million(raw.get("cache_creation_input_token_cost"))
    caching = raw.get("supports_prompt_caching")
    window = _window(raw.get("max_input_tokens"))
    if read is None and write is None and caching is None and window is None:
        return None
    out: dict[str, Any] = {}
    if window is not None:
        out["context_window"] = window
    if caching is not None:
        out["caching"] = bool(caching)
    explicit = any(raw.get(flag) for flag in facts.get("breakpoint_flags") or ())
    mode = (
        "explicit" if explicit else ((facts.get("providers") or {}).get(raw.get("litellm_provider")) or {}).get("mode")
    )
    if mode:
        out["mode"] = mode
    if isinstance(raw.get("prompt_cache_min_tokens"), int):
        out["min_tokens"] = raw["prompt_cache_min_tokens"]
    price = {
        "read": read,
        "write": write,
        "write_1h": per_million(raw.get("cache_creation_input_token_cost_above_1hr")),
    }
    price = {key: value for key, value in price.items() if value is not None}
    if price:
        out["price"] = price
    return out


def merge(litellm: dict[str, Any], modelsdev: dict[str, Any], facts: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """One record per model key: LiteLLM keys as they are, plus the models.dev models LiteLLM does not know."""
    models: dict[str, dict[str, Any]] = {}
    for key, raw in litellm.items():
        if key == "sample_spec" or not isinstance(raw, dict) or raw.get("mode") not in MODES:
            continue
        entry = _entry(raw, facts)
        if entry:
            models[key] = entry
    known = {bare_id(key) for key in litellm}
    for vendor, provider in MODELSDEV_PROVIDERS.items():
        for model_id, raw in ((modelsdev.get(vendor) or {}).get("models") or {}).items():
            if not isinstance(raw, dict) or bare_id(model_id) in known:
                continue
            cost = raw.get("cost") if isinstance(raw.get("cost"), dict) else {}
            price = {"read": cost.get("cache_read"), "write": cost.get("cache_write")}
            price = {k: round(float(v), 6) for k, v in price.items() if isinstance(v, (int, float)) and v}
            window = _window((raw.get("limit") or {}).get("context") if isinstance(raw.get("limit"), dict) else None)
            if not price and window is None:
                continue
            entry: dict[str, Any] = {}
            if window is not None:
                entry["context_window"] = window
            if price:
                entry["caching"] = True
                entry["price"] = price
                mode = ((facts.get("providers") or {}).get(provider) or {}).get("mode")
                if mode:
                    entry["mode"] = mode
            models[model_id] = entry
    return dict(sorted(models.items()))


def render(models: dict[str, dict[str, Any]], sources: list[dict[str, Any]], version: str) -> str:
    """The file text: the header as indented JSON and one model per line, so a refresh diffs by model."""
    top = {"apiVersion": "mas/v1", "kind": "LlmModelData", "metadata": {"name": "models", "version": version}}
    head = json.dumps(top, indent=2)[:-2]  # without the closing brace
    listed = json.dumps(sources, indent=2).replace("\n", "\n    ")
    rows = ",\n".join(
        f"      {json.dumps(key)}: {json.dumps(value, separators=(',', ':'))}" for key, value in models.items()
    )
    return f'{head},\n  "spec": {{\n    "sources": {listed},\n    "models": {{\n{rows}\n    }}\n  }}\n}}\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the file would change")
    parser.add_argument("--from-litellm", type=Path, help="a saved LiteLLM table instead of the network")
    parser.add_argument("--from-modelsdev", type=Path, help="a saved models.dev api.json instead of the network")
    parser.add_argument("--output", type=Path, default=DATA_PATH)
    args = parser.parse_args(argv)

    lite_bytes = args.from_litellm.read_bytes() if args.from_litellm else fetch(LITELLM_URL)
    dev_bytes = args.from_modelsdev.read_bytes() if args.from_modelsdev else fetch(MODELSDEV_URL)
    facts = _facts(FACTS_PATH)
    models = merge(json.loads(lite_bytes), json.loads(dev_bytes), facts)
    sources = [
        {"id": "litellm", "url": LITELLM_URL, "sha256": hashlib.sha256(lite_bytes).hexdigest()},
        {"id": "models.dev", "url": MODELSDEV_URL, "sha256": hashlib.sha256(dev_bytes).hexdigest()},
        {"id": "facts", "url": "library-standard/src/mas/library/standard/lib/llm/data/llm-model-facts.yaml"},
    ]
    version = date.today().strftime("%Y.%m.%d")
    text = render(models, sources, version)
    if args.output.exists() and not args.check:
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if previous.get("spec", {}).get("models") == models:
            return 0  # same models: keep the file, so a source that only changed elsewhere opens no pull request
    if args.check:
        current = json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else {}
        return 0 if (current.get("spec") or {}).get("models") == models else 1
    args.output.write_text(text, encoding="utf-8")
    print(f"{len(models)} models, version {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
