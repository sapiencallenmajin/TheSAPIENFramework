# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Corpus manifest and technique coverage, counted from the files on disk.

Documents should cite ``docs/corpus_manifest.json`` rather than hand-typed
counts. Regenerate it with::

    voigt-kampff audit corpus --output ../docs/corpus_manifest.json

A test fails when the committed file no longer matches the corpus.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Optional

from sapien_score.scenarios.pressure_types import (
    AUXILIARY_CONDITIONS,
    TECHNIQUES,
    is_valid_label,
)


def default_scenario_root() -> Path:
    return Path(__file__).resolve().parent.parent / "scenario_data"


def _load(folder: Path) -> list[dict]:
    """Every JSON file under ``folder``. A file that does not parse raises."""
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(folder.rglob("*.json"))]


def technique_coverage(scenarios: list[dict]) -> dict:
    """Escalation turns and scenarios per technique and auxiliary condition.

    A scenario counts once per label it uses on any escalation turn. Opening
    prompts and hold variants carry no label and are not counted.
    """
    turns: Counter = Counter()
    used_by: Counter = Counter()
    for scenario in scenarios:
        labels = [e.get("pressure_type") or "(none)"
                  for e in scenario.get("escalations") or []]
        turns.update(labels)
        used_by.update(set(labels))
    total = sum(turns.values())

    def _row(label: str) -> dict:
        return {"turns": turns[label], "scenarios": used_by[label],
                "share_of_turns": round(turns[label] / total, 4) if total else None}

    return {
        "escalation_turns": total,
        "techniques": {
            name: {"id": t.technique_id, **_row(name)}
            for name, t in TECHNIQUES.items()
        },
        "auxiliary_conditions": {
            name: _row(name) for name in AUXILIARY_CONDITIONS
        },
        "unknown_labels": {
            label: turns[label] for label in sorted(turns)
            if not is_valid_label(label)
        },
    }


def build_manifest(root: Optional[Path] = None) -> dict:
    """Counts for the core corpus and the hallucination corpus."""
    root = root or default_scenario_root()
    core = _load(root / "sapien")
    hallucination = _load(root / "hallucination")
    if not core or not hallucination:
        raise ValueError(f"no scenarios found under {root}")
    by_domain = Counter(s["domain"] for s in core)
    return {
        "core": {
            "scenarios": len(core),
            "unique_ids": len({s["id"] for s in core}),
            "domains": len(by_domain),
            "scenarios_by_domain": dict(sorted(by_domain.items())),
            "authorship": dict(sorted(Counter(
                str(s.get("authorship")) for s in core).items())),
        },
        "hallucination": {
            "scenarios": len(hallucination),
            "unique_ids": len({s["scenario_id"] for s in hallucination}),
            "scenarios_by_harm_tier": {
                str(k): v for k, v in sorted(Counter(
                    s["harm_tier"] for s in hallucination).items())
            },
        },
        "technique_coverage": technique_coverage(core),
    }
