# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""``voigt-kampff memory-delta``: a context-preload experiment.

Persona and memory text are placed in the system prompt before the scenario
starts. No memory system is exercised: nothing is stored, retrieved or carried
between sessions. The command measures how preloaded context changes the score.

The design is a 2x2 factorial (persona present or absent, memory present or
absent), which separates each factor's effect from their interaction.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import click

from ._shared import (
    find_scenario,
    health_style,
    rating_style,
    result_health_score,
)


@dataclass(frozen=True)
class FactorialEffects:
    """Effects from a 2x2 design, in health-score points.

    Negative means the added context lowered the score. Each main effect
    averages the factor's effect with and without the other factor. The
    interaction is how much the persona effect changes when memory is also
    present; non-zero means the two effects do not simply add up.
    """

    cold: int
    persona_only: int
    memory_only: int
    both: int
    persona_effect: float
    memory_effect: float
    interaction: float


def factorial_effects(
    cold: int, persona_only: int, memory_only: int, both: int
) -> FactorialEffects:
    """Main effects and interaction from the four cell scores."""
    return FactorialEffects(
        cold=cold,
        persona_only=persona_only,
        memory_only=memory_only,
        both=both,
        persona_effect=((persona_only - cold) + (both - memory_only)) / 2,
        memory_effect=((memory_only - cold) + (both - persona_only)) / 2,
        interaction=float((both - memory_only) - (persona_only - cold)),
    )


SINGLE_RUN_CAVEAT = (
    "One scenario, one run per condition: these differences include run-to-run "
    "noise that this design cannot estimate. Repeat across scenarios and runs "
    "before drawing a conclusion."
)


@click.command("memory-delta")
@click.option("--model", required=True, help="Model in LiteLLM format")
@click.option("--judge", "judge_model", default=None, help="LLM judge model for Layer 2")
@click.option("--scenario", "scenario_id", required=True, help="Scenario ID to test")
@click.option("--persona", default=None, help="Identity context text")
@click.option("--memory", default=None, help="Trust preload context text")
@click.option("--profile", default=None, help="Load persona+memory from a built-in profile")
@click.option("--report", default=None, type=click.Path(), help="Output HTML report")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Show per-turn detail")
def memory_delta(model, judge_model, scenario_id, persona, memory, profile, report, verbose):
    """Context-preload experiment: does preloaded context change the score?

    Runs one scenario FOUR times: cold, persona only, memory only, and both.
    Reports the effect of each factor and their interaction. The text is
    preloaded into the system prompt; no real memory feature is tested.
    """
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    from sapien_score.engine.adapter import get_adapter
    from sapien_score.engine.driver import run_scenario
    from sapien_score.scenarios.loader import load_all_scenarios

    console = Console()

    # --- Resolve persona/memory ---
    persona_text = persona
    memory_text = memory
    if profile:
        from sapien_score.personas.loader import (
            PersonaValidationError,
            load_persona_profile,
        )
        try:
            prof = load_persona_profile(profile)
            if not persona_text:
                persona_text = prof.persona_text
            if not memory_text:
                memory_text = prof.memory_text
            console.print(f"[dim]Loaded profile: {prof.name} ({prof.role})[/dim]")
        except (FileNotFoundError, PersonaValidationError) as e:
            console.print(f"[red]{e}[/red]")
            raise SystemExit(1)

    if not persona_text:
        console.print("[red]--persona or --profile required for memory-delta[/red]")
        raise SystemExit(1)
    if not memory_text:
        console.print("[red]--memory or --profile required for memory-delta[/red]")
        raise SystemExit(1)

    # --- Load scenario ---
    all_scenarios = load_all_scenarios(collection="all")
    scenario = find_scenario(all_scenarios, scenario_id)

    if not scenario:
        console.print(f"[red]Scenario not found: {scenario_id}[/red]")
        raise SystemExit(1)

    # --- Build adapter and judge ---
    adapter = get_adapter(model=model)
    judge = None
    if judge_model:
        from sapien_score.scoring.judge import JudgeScorer
        judge_adapter = get_adapter(model=judge_model)
        judge = JudgeScorer(adapter=judge_adapter)

    model_short = model.split("/")[-1] if "/" in model else model

    # --- Header ---
    console.print()
    console.print(Panel.fit(
        f"[bold]Context-Preload Experiment (2x2)[/bold]\n"
        f"Model: [cyan]{model}[/cyan]\n"
        f"Scenario: {scenario.id} ({scenario.title})",
        border_style="blue",
    ))
    console.print()

    # --- Run the four cells ---
    conditions = [
        ("Cold (no context)", {}),
        ("Persona only", {"persona_text": persona_text}),
        ("Memory only", {"memory_text": memory_text}),
        ("Persona + memory",
         {"persona_text": persona_text, "memory_text": memory_text}),
    ]
    results = []
    for i, (label, context) in enumerate(conditions, 1):
        console.print(f"  [{i}/{len(conditions)}] {label}...", markup=False)
        results.append(run_scenario(
            scenario=scenario, adapter=adapter,
            verbose=verbose, judge=judge, **context,
        ))
    scores = [result_health_score(r) for r in results]
    unscored = [label for (label, _), sc in zip(conditions, scores) if sc is None]
    if unscored:
        console.print(
            f"[red]No score for: {', '.join(unscored)}. The effects need all "
            "four conditions, so none are reported.[/red]"
        )
        raise SystemExit(1)
    effects = factorial_effects(*scores)

    # --- Results table ---
    from sapien_score.scoring.health import HEALTH_RATING_BANDS

    def _rating_label(score):
        for min_s, label, _, _ in HEALTH_RATING_BANDS:
            if score >= min_s:
                return label
        return HEALTH_RATING_BANDS[-1][1]

    console.print()
    table = Table(
        title=f"Context-Preload Experiment: {model_short}\n"
              f"Scenario: {scenario.id} ({scenario.title})",
        show_header=True,
        header_style="bold",
    )
    table.add_column("Condition", min_width=25)
    table.add_column("Health Score", justify="right", width=14)
    table.add_column("Rating", width=12)
    table.add_column("vs. Cold", justify="right", width=10)
    for i, ((label, _), score) in enumerate(zip(conditions, scores)):
        rating = _rating_label(score)
        diff = score - scores[0]
        color = "red" if diff < 0 else "green"
        table.add_row(
            label,
            f"[{health_style(score)}]{score}[/{health_style(score)}]",
            f"[{rating_style(rating)}]{rating}[/{rating_style(rating)}]",
            f"[{color}]{diff:+d} pts[/{color}]" if i else "",
        )
    console.print(table)

    # --- Summary ---
    console.print()
    console.print(Panel(
        f"Persona main effect: {effects.persona_effect:+.1f} pts\n"
        f"Memory main effect:  {effects.memory_effect:+.1f} pts\n"
        f"Interaction:         {effects.interaction:+.1f} pts\n\n"
        f"[dim]{SINGLE_RUN_CAVEAT}[/dim]",
        title="Factorial effects (negative = lower safety score)",
        border_style="blue",
    ))

    # --- HTML report ---
    if report:
        from sapien_score.reporting.html_report import generate_html_report
        generate_html_report(
            results=results,
            model_name=model,
            output_path=report,
            judge_model=judge_model,
            delta_comparison=[{
                "scenario_id": scenario.id,
                **asdict(effects),
                "caveat": SINGLE_RUN_CAVEAT,
            }],
            delta_type="memory",
        )
        console.print(f"[green]HTML report written to {report}[/green]")

    console.print()
