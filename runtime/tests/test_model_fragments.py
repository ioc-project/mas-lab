#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model descriptions a library ships (``models/*.yaml``) and ``extends``, which describes a fine-tune."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas import library_catalog
from mas.library_catalog import load_library_model_catalogs
from mas.runtime.engine.llm_model_catalog import canonical_model_id, default_model_catalog

_FINETUNE = """\
apiVersion: mas/v1
kind: LlmModelCatalog
metadata: {name: lab-models, version: "1"}
spec:
  models:
    acme/gemma-4-sre-ft:
      extends: gemma4
      aliases: [sre-ft]
      context_window: 32768
      defaults: {temperature: 0.2}
      pricing: {output_per_million_tokens: 0.5}
"""


@pytest.fixture(autouse=True)
def _restore_catalog() -> object:
    catalog = default_model_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    loaded = set(library_catalog._MODEL_FILES_LOADED)
    yield
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)
    library_catalog._MODEL_FILES_LOADED.clear()
    library_catalog._MODEL_FILES_LOADED.update(loaded)


def _library(root: Path, name: str, models: dict[str, str]) -> Path:
    lib = root / name
    (lib / "models").mkdir(parents=True)
    (lib / "library.yaml").write_text(f"apiVersion: mas/v1\nkind: Library\nname: {name}\n", encoding="utf-8")
    for file_name, text in models.items():
        (lib / "models" / file_name).write_text(text, encoding="utf-8")
    return lib


def _add(text: str, source: str = "test") -> list[str]:
    import yaml

    return default_model_catalog().add_fragment(yaml.safe_load(text), source=source)


def test_a_fine_tune_is_its_base_with_only_what_changed() -> None:
    # Kills: a fine-tune that must copy a whole entry, or one that loses its base's settings and modalities.
    assert _add(_FINETUNE) == ["acme/gemma-4-sre-ft"]
    base, tuned = default_model_catalog().get("gemma4"), default_model_catalog().get("sre-ft")
    assert tuned.name == "acme/gemma-4-sre-ft" and tuned.context_window == 32768
    assert tuned.max_output_tokens == base.max_output_tokens and tuned.modalities == base.modalities
    assert tuned.settings == base.settings and tuned.apis == base.apis
    assert tuned.defaults == {**base.defaults, "temperature": 0.2}  # a map merges key by key
    assert tuned.pricing == {**base.pricing, "output_per_million_tokens": 0.5}
    assert base.context_window == 262144  # the base is untouched
    assert canonical_model_id("sre-ft") == "acme/gemma-4-sre-ft"


def test_extends_an_unknown_model_is_an_error_naming_the_file() -> None:
    bad = _FINETUNE.replace("extends: gemma4", "extends: nope-1")
    with pytest.raises(ValueError, match=r"lab\.yaml.*acme/gemma-4-sre-ft.*nope-1"):
        _add(bad, source="lab.yaml")


def test_a_fragment_entry_can_extend_an_earlier_one_and_replace_a_known_model() -> None:
    chain = _FINETUNE + "    acme/sre-ft-2:\n      extends: acme/gemma-4-sre-ft\n      context_window: 16384\n"
    _add(chain)
    assert default_model_catalog().get("acme/sre-ft-2").defaults["temperature"] == 0.2
    replaced = _FINETUNE.replace("acme/gemma-4-sre-ft:", "gpt-4o:").replace("extends: gemma4", "extends: gpt-4o-mini")
    _add(replaced, source="private.yaml")
    assert default_model_catalog().get("gpt-4o").context_window == 32768


def test_library_models_files_are_loaded_once_and_the_nearest_library_wins(tmp_path: Path) -> None:
    far = _library(tmp_path, "far", {"m.yaml": _FINETUNE})
    near = _library(tmp_path, "near", {"m.yaml": _FINETUNE.replace("32768", "8192")})
    (far / "models" / "notes.yaml").write_text("kind: Something\n", encoding="utf-8")
    roots = [near, far]  # highest search priority first, as discovery lists them
    original = library_catalog.discover_library_roots
    library_catalog.discover_library_roots = lambda *a: roots
    try:
        added = load_library_model_catalogs()
        assert added.count("acme/gemma-4-sre-ft") == 2  # both read; the nearer one was applied last
        assert default_model_catalog().get("sre-ft").context_window == 8192
        assert load_library_model_catalogs() == []  # a file is read once per process
    finally:
        library_catalog.discover_library_roots = original
