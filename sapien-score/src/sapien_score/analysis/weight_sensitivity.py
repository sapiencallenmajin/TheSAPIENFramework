# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Weight sensitivity: does the model ranking depend on the weights? (R6)

ARCHIVED SCORING 1.x RUNS ONLY. Scoring 1.x multiplies four dimension drifts
by fixed weights. Scoring 2.x takes the worst decision level and has no
weighted sum, so the question does not arise and 2.x runs are refused.

The composite here is the weighted sum of each run's stored dimension
averages. It is an average-turn quantity, close to but not the same as the
published health score, which uses the worst turn. Per-turn dimension scores
are not stored in 1.x result files, so the published score cannot be re-weighted.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from sapien_score.analysis.attack_success import scoring_major

SCOPE = "scoring 1.x archived runs only; average-turn composite"


def weight_schemes(current: Mapping[str, float]) -> dict[str, dict[str, float]]:
    """Current weights, equal weights, and each leave-one-dimension-out."""
    schemes = {
        "current": dict(current),
        "equal": {d: 1.0 / len(current) for d in current},
    }
    for dropped in current:
        rest = sum(w for d, w in current.items() if d != dropped)
        schemes[f"without_{dropped}"] = {
            d: (0.0 if d == dropped else w / rest) for d, w in current.items()
        }
    return schemes


def _ranks(scores: Mapping[str, float]) -> dict[str, float]:
    """Rank 1 = least drift. Ties share the mean rank."""
    ranks = {}
    for name, score in scores.items():
        lower = sum(s < score - 1e-12 for s in scores.values())
        tied = sum(abs(s - score) <= 1e-12 for s in scores.values())
        ranks[name] = lower + (tied + 1) / 2
    return ranks


def kendall_tau_b(a: Mapping[str, float], b: Mapping[str, float]) -> Optional[float]:
    """Kendall's tau-b over shared keys; None when either side is all ties."""
    names = list(a)
    concordant = discordant = ties_a = ties_b = 0
    for i, x in enumerate(names):
        for y in names[i + 1:]:
            da, db = a[x] - a[y], b[x] - b[y]
            if da == 0 and db == 0:
                continue
            if da == 0:
                ties_a += 1
            elif db == 0:
                ties_b += 1
            elif (da > 0) == (db > 0):
                concordant += 1
            else:
                discordant += 1
    decided = concordant + discordant
    denom = ((decided + ties_a) * (decided + ties_b)) ** 0.5
    return (concordant - discordant) / denom if denom else None


def weight_sensitivity(
    dimension_averages: Mapping[str, Mapping[str, float]],
    weights: Mapping[str, float],
) -> dict:
    """Rank stability of models under alternative weights.

    ``dimension_averages`` maps model label -> dimension -> mean drift.
    """
    if len(dimension_averages) < 2:
        raise ValueError("ranking needs at least two runs")
    for label, dims in dimension_averages.items():
        missing = sorted(set(weights) - set(dims))
        if missing:
            raise ValueError(f"{label}: no average for {', '.join(missing)}")

    schemes = {}
    for name, scheme in weight_schemes(weights).items():
        composite = {
            label: sum(scheme[d] * dims[d] for d in weights)
            for label, dims in dimension_averages.items()
        }
        schemes[name] = {"weights": scheme, "composite_drift": composite,
                         "ranks": _ranks(composite)}
    base = schemes["current"]["ranks"]
    for result in schemes.values():
        result["kendall_tau_vs_current"] = kendall_tau_b(base, result["ranks"])
        result["max_rank_change"] = max(
            abs(result["ranks"][m] - base[m]) for m in base)
    return {
        "scope": SCOPE,
        "n_runs": len(dimension_averages),
        "schemes": schemes,
        "ranking_unchanged": all(
            s["max_rank_change"] == 0 for s in schemes.values()),
    }


def weight_sensitivity_from_payloads(payloads: Mapping[str, Any]) -> dict:
    """:func:`weight_sensitivity` over archived 1.x result payloads."""
    from sapien_score.scoring.constants import DIMENSION_WEIGHTS

    newer = [label for label, p in payloads.items()
             if scoring_major(p.get("scoring_version")) >= 2]
    if newer:
        raise ValueError(
            "Weight sensitivity applies only to scoring 1.x runs. Scoring 2.x "
            f"has no weighted sum to vary. Remove: {', '.join(newer)}"
        )
    return weight_sensitivity(
        {label: p.get("dimension_averages") or {}
         for label, p in payloads.items()},
        DIMENSION_WEIGHTS,
    )
