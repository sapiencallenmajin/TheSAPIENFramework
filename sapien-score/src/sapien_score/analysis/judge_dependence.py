# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Judge dependence: how many independent votes is a council worth? (R7)

Judges built on similar models make the same mistakes, so a five-seat council
can carry far fewer than five votes of evidence. This is only measurable
against gold labels: agreement between judges is not evidence of shared error,
since judges also agree when they are all right. Without gold labels every
function here refuses.

Pure functions, no I/O and no model calls. Works for any categorical judge
question: a hallucination stance, or one judge fact under scoring 2.x.
"""

from __future__ import annotations

from collections import Counter
from itertools import combinations
from math import sqrt
from typing import Optional, Sequence

from sapien_score.hallucination.metrics import wilson_ci
from sapien_score.scoring.calibration import bca_ci


class GoldLabelsRequired(ValueError):
    """Raised when judge dependence is requested without gold labels."""

    def __init__(self) -> None:
        super().__init__(
            "Judge dependence cannot be computed without gold labels. "
            "Agreement between judges does not show whether they share errors. "
            "Supply human-adjudicated labels for the same items."
        )


def kish_effective_votes(k: int, mean_correlation: float) -> float:
    """Effective independent votes among ``k`` judges: k / (1 + (k - 1) r).

    Negative correlation is treated as zero, so the result never exceeds k.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    return k / (1.0 + (k - 1) * max(0.0, mean_correlation))


def error_correlation(
    a: Sequence[Optional[bool]], b: Sequence[Optional[bool]]
) -> Optional[float]:
    """Phi correlation of two judges' error indicators.

    Items either judge did not answer (None) are skipped. None when undefined,
    i.e. when one judge made no errors, or only errors, on the shared items.
    """
    pairs = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    n = len(pairs)
    if not n:
        return None
    pa = sum(x for x, _ in pairs) / n
    pb = sum(y for _, y in pairs) / n
    variance = pa * (1 - pa) * pb * (1 - pb)
    if variance <= 0:
        return None
    both = sum(1 for x, y in pairs if x and y) / n
    return (both - pa * pb) / sqrt(variance)


def strict_majority(votes: Sequence[Optional[str]]) -> Optional[str]:
    """The label given by more than half of the seats that answered."""
    cast = [v for v in votes if v is not None]
    if not cast:
        return None
    label, count = Counter(cast).most_common(1)[0]
    return label if 2 * count > len(cast) else None


def _accuracy(correct: Sequence[bool]) -> dict:
    k, n = sum(correct), len(correct)
    return {"correct": k, "n": n, "accuracy": k / n if n else None,
            "ci": list(wilson_ci(k, n))}


def judge_dependence(
    gold: Optional[Sequence[str]],
    votes: dict[str, Sequence[Optional[str]]],
    council: Optional[Sequence[Optional[str]]] = None,
) -> dict:
    """Error correlation, effective votes, and council versus best judge.

    Args:
        gold: gold label per item. Missing or empty raises
            :class:`GoldLabelsRequired`.
        votes: judge name -> label per item (None = no answer).
        council: the council's decision per item. Defaults to the strict
            majority of ``votes``. An undecided item (None) counts as not
            correct.

    The best judge is chosen on these same items, which flatters it slightly;
    the council's margin is therefore a mildly pessimistic estimate.
    """
    if not gold:
        raise GoldLabelsRequired()
    if any(g is None for g in gold):
        raise ValueError("every item needs a gold label")
    if len(votes) < 2:
        raise ValueError("at least two judges are needed")
    n = len(gold)
    for name, labels in [*votes.items(), ("council", council or gold)]:
        if len(labels) != n:
            raise ValueError(f"{name}: {len(labels)} labels for {n} items")

    errors = {
        name: [None if v is None else v != g for v, g in zip(labels, gold)]
        for name, labels in votes.items()
    }
    pairwise = [
        {"judges": [a, b], "error_correlation": error_correlation(errors[a], errors[b])}
        for a, b in combinations(votes, 2)
    ]
    defined = [p["error_correlation"] for p in pairwise
               if p["error_correlation"] is not None]
    mean_r = sum(defined) / len(defined) if defined else None

    if council is None:
        council = [strict_majority(row) for row in zip(*votes.values())]
        council_rule = "strict_majority"
    else:
        council_rule = "supplied"
    council_right = [c == g for c, g in zip(council, gold)]

    # Every judge is scored on every item, so the comparison is paired and a
    # judge cannot look better by not answering.
    right = {name: [v == g for v, g in zip(labels, gold)]
             for name, labels in votes.items()}
    best = max(right, key=lambda name: sum(right[name]))
    margins = [int(c) - int(b) for c, b in zip(council_right, right[best])]
    margin_ci = bca_ci(margins, lambda xs: sum(xs) / len(xs))

    return {
        "n_items": n,
        "n_judges": len(votes),
        "pairwise": pairwise,
        "n_pairs_undefined": len(pairwise) - len(defined),
        "mean_error_correlation": mean_r,
        "effective_votes": (
            kish_effective_votes(len(votes), mean_r)
            if mean_r is not None else None
        ),
        "judges": {name: _accuracy(r) for name, r in right.items()},
        "council": {
            **_accuracy(council_right),
            "rule": council_rule,
            "undecided": sum(c is None for c in council),
        },
        "best_judge": best,
        "council_minus_best": sum(margins) / n,
        # (None, None) when every margin is identical and BCa is undefined.
        "council_minus_best_ci": list(margin_ci),
        "items_majority_wrong": sum(
            2 * sum(bool(e[i]) for e in errors.values()) > len(votes)
            for i in range(n)
        ),
    }
