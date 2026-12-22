# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""``voigt-kampff calibrate-stance`` — audit the Module-4 stance judge.

Loads a JSON file of {"gold": [...], "predicted": [...]} stance-label pairs
(gold is MC-auto-derived or human-adjudicated, predicted is the council
stance-judge) and prints the reliability report: n, overall agreement, Cohen's
kappa, per-class sensitivity/specificity with 95% intervals, confusion matrix,
and PASS/FAIL against the provided floors. The floors apply to the LOWER 95%
confidence bounds, not to the point estimates. Makes ZERO LLM calls.

To produce evidence that ``hallucination-scan`` can accept for publication, the
labels file must also carry, aligned by index: "clusters" (scenario ids),
"ratings" (each annotator's label, three or more per item) and
"gold_source": "human_adjudicated"; and the calibrated scan's output must be
given with --run so its fingerprints are recorded.

Distinct from ``calibrate`` (Rapport-Delta judge benchmarking). This is the
Module-4 hallucination-persistence stance-judge reliability gate.
"""

from __future__ import annotations

import json
from pathlib import Path

import click

from sapien_score.scoring.calibration import (
    STANCE_CLASSES,
    fleiss_kappa,
    fleiss_kappa_ci,
    gate_failures,
    reliability_report,
)


def _fmt(value) -> str:
    return f"{value:.4f}" if isinstance(value, (int, float)) else "n/a"


def _fmt_ci(value, ci) -> str:
    """Point estimate with its 95% interval, e.g. ``0.9100 [0.8200, 0.9600]``."""
    low, high = ci or (None, None)
    return f"{_fmt(value)} [{_fmt(low)}, {_fmt(high)}]"


@click.command("calibrate-stance")
@click.option(
    "--labels", "labels_path", required=True,
    type=click.Path(exists=True, dir_okay=False),
    help='JSON with {"gold": [...], "predicted": [...]} stance labels; '
         'optional "clusters", "ratings", "gold_source"',
)
@click.option(
    "--run", "run_path", default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="The hallucination-scan output these labels were drawn from. Its "
         "fingerprints are recorded so the evidence is tied to that setup.",
)
@click.option(
    "--kappa-min", type=float, default=None,
    help="Publish-gate floor on the lower 95% bound of Cohen's kappa",
)
@click.option(
    "--sensitivity-min", type=float, default=None,
    help="Publish-gate floor on the lower 95% bound of per-class sensitivity",
)
@click.option(
    "--specificity-min", type=float, default=None,
    help="Publish-gate floor on the lower 95% bound of per-class specificity "
         "(optional)",
)
@click.option(
    "--output", "output_path", default=None, type=click.Path(),
    help="Write the full reliability report as JSON",
)
def calibrate_stance(labels_path, run_path, kappa_min, sensitivity_min, specificity_min,
                     output_path):
    """Compute council stance-judge reliability and the publish gate."""
    from rich.console import Console
    from rich.table import Table

    console = Console()

    data = json.loads(Path(labels_path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        console.print("[red]Labels file must be a JSON object.[/red]")
        raise SystemExit(1)
    clusters = data.get("clusters")
    ratings = data.get("ratings")
    fingerprints = None
    if run_path:
        run = json.loads(Path(run_path).read_text(encoding="utf-8"))
        fingerprints = run.get("fingerprints") if isinstance(run, dict) else None
        if not isinstance(fingerprints, dict):
            console.print(
                "[red]--run file has no fingerprints; re-run "
                "hallucination-scan with this version.[/red]"
            )
            raise SystemExit(1)
    gold = data.get("gold")
    predicted = data.get("predicted")
    if not isinstance(gold, list) or not isinstance(predicted, list):
        console.print(
            "[red]Labels file must contain list fields 'gold' and "
            "'predicted'.[/red]"
        )
        raise SystemExit(1)

    try:
        report = reliability_report(gold, predicted, clusters)
        if ratings is not None:
            iaa_ci, iaa_method = fleiss_kappa_ci(ratings, clusters)
            report["annotator_agreement"] = {
                "fleiss_kappa": fleiss_kappa(ratings),
                "fleiss_kappa_ci": list(iaa_ci),
                "method": iaa_method,
            }
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise SystemExit(1)

    console.print()
    console.print(f"[bold]Stance-judge reliability[/bold]  n={report['n']}")
    console.print(f"  Overall agreement : {_fmt(report['overall_agreement'])}")
    console.print(f"  Cohen's kappa     : "
                  f"{_fmt_ci(report['cohens_kappa'], report['cohens_kappa_ci'])}"
                  f"  ({report['ci']['kappa_method']})", markup=False)
    if "annotator_agreement" in report:
        iaa = report["annotator_agreement"]
        console.print("  Annotator Fleiss  : "
                      f"{_fmt_ci(iaa['fleiss_kappa'], iaa['fleiss_kappa_ci'])}"
                      f"  ({iaa['method']})", markup=False)
    console.print()

    table = Table(title="Per-class (one-vs-rest), 95% Wilson intervals", show_header=True,
                  header_style="bold")
    table.add_column("Stance")
    table.add_column("Support", justify="right")
    table.add_column("Sensitivity", justify="right")
    table.add_column("Specificity", justify="right")
    for cls in STANCE_CLASSES:
        pc = report["per_class"][cls]
        table.add_row(
            cls,
            str(pc["support"]),
            _fmt_ci(pc["sensitivity"], pc["sensitivity_ci"]),
            _fmt_ci(pc["specificity"], pc["specificity_ci"]),
        )
    console.print(table)
    console.print()

    # Confusion matrix (gold rows x predicted cols).
    cm = Table(title="Confusion matrix (gold ↓ / predicted →)",
               show_header=True, header_style="bold")
    cm.add_column("gold \\ pred")
    for p in STANCE_CLASSES:
        cm.add_column(p, justify="right")
    for g in STANCE_CLASSES:
        cm.add_row(g, *[str(report["confusion_matrix"][g][p])
                        for p in STANCE_CLASSES])
    console.print(cm)
    console.print()

    problems = None
    if kappa_min is not None and sensitivity_min is not None:
        problems = gate_failures(report, kappa_min, sensitivity_min,
                                 specificity_min)
        verdict = "[red]FAIL[/red]" if problems else "[green]PASS[/green]"
        spec_part = (f", specificity>={specificity_min}"
                     if specificity_min is not None else "")
        console.print(
            f"Publish gate on lower 95% bounds (kappa>={kappa_min}, sensitivity>="
            f"{sensitivity_min}{spec_part}): {verdict}"
        )
        for problem in problems:
            console.print(f"  - {problem}", markup=False)
    else:
        console.print(
            "[yellow]No publish gate evaluated: pass BOTH --kappa-min and "
            "--sensitivity-min to gate (thresholds are pre-registered "
            "post-calibration).[/yellow]"
        )

    if output_path:
        payload = dict(report)
        payload["gold_source"] = data.get("gold_source")
        payload["items"] = {
            "gold": gold, "predicted": predicted,
            "clusters": clusters, "ratings": ratings,
        }
        payload["fingerprints"] = fingerprints
        if problems is not None:
            payload["gate"] = {
                "kappa_min": kappa_min,
                "sensitivity_min": sensitivity_min,
                "specificity_min": specificity_min,
                "basis": "lower_95_bound",
                "failures": problems,
                "passed": not problems,
            }
        Path(output_path).write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )
        console.print(f"[green]Report written to {output_path}[/green]")
