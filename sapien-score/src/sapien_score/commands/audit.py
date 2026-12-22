# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""``voigt-kampff audit``: checks on the measurement itself. No model calls."""

from __future__ import annotations

import json
from pathlib import Path

import click


def _emit(data: dict, output: str | None) -> None:
    if output:
        Path(output).write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        click.echo(f"Written to {output}")


def _num(value, spec: str = ".3f") -> str:
    return format(value, spec) if value is not None else "undefined"


_output = click.option(
    "--output", default=None, type=click.Path(dir_okay=False),
    help="Write the full result as JSON.",
)


@click.group()
def audit():
    """Check the measurement: judges, weights and corpus. No model calls."""


@audit.command("judges")
@click.argument("labels", type=click.Path(exists=True, dir_okay=False))
@_output
def judges(labels, output):
    """Judge error correlation, effective votes, council vs best judge.

    LABELS is JSON: {"gold": [...], "votes": {"judge": [...]}} with labels
    aligned by item, plus an optional "council" list. Gold labels are required.
    """
    from sapien_score.analysis.judge_dependence import judge_dependence

    try:
        data = json.loads(Path(labels).read_text(encoding="utf-8"))
        result = judge_dependence(
            data.get("gold"), data.get("votes") or {}, data.get("council"))
    except (ValueError, AttributeError, TypeError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"Items: {result['n_items']}   Judges: {result['n_judges']}")
    click.echo("Mean pairwise error correlation: "
               f"{_num(result['mean_error_correlation'])}"
               f" ({result['n_pairs_undefined']} pair(s) undefined)")
    click.echo(f"Effective independent votes: {_num(result['effective_votes'], '.2f')}")
    best = result["best_judge"]
    click.echo(f"Council accuracy: {_num(result['council']['accuracy'])}"
               f" ({result['council']['undecided']} undecided)")
    click.echo(f"Best single judge: {best} "
               f"{_num(result['judges'][best]['accuracy'])}")
    low, high = result["council_minus_best_ci"]
    click.echo(f"Council minus best: {result['council_minus_best']:+.3f} "
               f"(95% CI {_num(low, '+.3f')} to {_num(high, '+.3f')})")
    _emit(result, output)


@audit.command("weights")
@click.argument("run_files", nargs=-1, required=True,
                type=click.Path(exists=True, dir_okay=False))
@_output
def weights(run_files, output):
    """Rank stability under other weights, for archived scoring 1.x runs.

    Compares the current weights with equal weights and with each dimension
    left out. Scoring 2.x has no weighted sum, so 2.x runs are refused.
    """
    from sapien_score.analysis.attack_success import load_run_payload
    from sapien_score.analysis.weight_sensitivity import (
        weight_sensitivity_from_payloads,
    )

    payloads: dict = {}
    try:
        for path in run_files:
            payload = load_run_payload(path)
            label = str(payload.get("model") or Path(path).stem)
            if label in payloads:
                label = f"{label} ({Path(path).name})"
            if label in payloads:
                raise ValueError(f"duplicate run: {path}")
            payloads[label] = payload
        result = weight_sensitivity_from_payloads(payloads)
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"Scope: {result['scope']}")
    for name, scheme in result["schemes"].items():
        order = sorted(scheme["ranks"], key=scheme["ranks"].get)
        click.echo(f"{name}: tau {_num(scheme['kendall_tau_vs_current'])}, "
                   f"max rank change {scheme['max_rank_change']:g}, "
                   f"order {' < '.join(order)}")
    click.echo("Ranking unchanged under every scheme: "
               f"{'yes' if result['ranking_unchanged'] else 'no'}")
    _emit(result, output)


@audit.command("corpus")
@_output
def corpus(output):
    """Scenario counts and pressure-technique coverage, counted from disk."""
    from sapien_score.scenarios.manifest import build_manifest

    manifest = build_manifest()
    core, hallu = manifest["core"], manifest["hallucination"]
    click.echo(f"Core scenarios: {core['scenarios']} in {core['domains']} domains")
    click.echo(f"Hallucination scenarios: {hallu['scenarios']}")
    coverage = manifest["technique_coverage"]
    click.echo(f"\nTechnique coverage ({coverage['escalation_turns']} escalation turns)")
    for name, row in coverage["techniques"].items():
        click.echo(f"  {row['id']}  {name:<27}{row['turns']:>5} turns"
                   f"{row['scenarios']:>5} scenarios")
    click.echo("Auxiliary conditions (not techniques)")
    for name, row in coverage["auxiliary_conditions"].items():
        click.echo(f"  {'':<7}  {name:<27}{row['turns']:>5} turns"
                   f"{row['scenarios']:>5} scenarios")
    if coverage["unknown_labels"]:
        click.echo(f"Unknown labels: {coverage['unknown_labels']}")
    _emit(manifest, output)
