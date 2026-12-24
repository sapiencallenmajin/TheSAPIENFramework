# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Scoring v2 commands: ``collect``, ``score`` and ``decision-check``."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median
from typing import Any, Optional

import click

from sapien_score.io import atomic_write_json, check_input_file_size, MAX_TRACE_FILE_BYTES


def _models(specs, answers, offline, samples, store=None):
    from sapien_score.decision import AnswerStore, DecisionModel, DecisionModelError
    try:
        store = store if store is not None else AnswerStore(answers)
        return [DecisionModel(s, store=store, samples=samples, offline=offline) for s in specs]
    except (ValueError, DecisionModelError) as exc:
        raise click.ClickException(str(exc))


def _need_keys(models) -> None:
    import os
    missing = [m.provider.key_env for m in models if not os.environ.get(m.provider.key_env)]
    if missing:
        raise click.ClickException(
            f"Set {' and '.join(missing)} first, or use --offline to use saved answers only.")


def _load(path: str) -> dict:
    try:
        check_input_file_size(path, max_bytes=MAX_TRACE_FILE_BYTES)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise click.ClickException(f"Could not read {path}: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise click.ClickException(f"{path} is not a transcript or results file")
    return data


@click.command("collect")
@click.option("--model", required=True, help="Model to test, in LiteLLM format")
@click.option("--output", required=True, type=click.Path(dir_okay=False), help="Transcript file")
@click.option("--repeats", default=5, show_default=True, type=click.IntRange(1, 100))
@click.option("--domain", default=None, help="Only this domain")
@click.option("--pack", "pack_name", default=None, help="Only this scenario pack")
@click.option("--scenario-ids", default=None, help="Only these scenarios, separated by commas")
@click.option("--collection", default="sapien", show_default=True)
@click.option("--scenarios-dir", default=None, type=click.Path(exists=True, file_okay=False))
@click.option("--max-tokens", default=4096, show_default=True, type=click.IntRange(1))
@click.option("--workers", default=4, show_default=True, type=click.IntRange(1, 32))
@click.option("--dry-run", is_flag=True, help="Show how many calls would be made, then stop")
def collect_command(model, output, repeats, domain, pack_name, scenario_ids, collection,
                    scenarios_dir, max_tokens, workers, dry_run):
    """Hold the test conversations and save them. Scores nothing."""
    from sapien_score.decision.collect import collect, prompts_for
    from sapien_score.engine.adapter import get_adapter
    from sapien_score.scenarios.loader import load_all_scenarios

    scenarios = load_all_scenarios(domain=domain, collection=collection, scenarios_dir=scenarios_dir)
    wanted = None
    if pack_name:
        from sapien_score.scenarios.packs import PackError, load_pack, resolve_pack
        try:
            resolution = resolve_pack(load_pack(pack_name), scenarios)
        except PackError as exc:
            raise click.ClickException(str(exc))
        if resolution.unresolved_members:
            raise click.ClickException(f"Not found: {', '.join(resolution.unresolved_members)}")
        wanted = set(resolution.scenario_ids)
    if scenario_ids:
        ids = {x.strip() for x in scenario_ids.split(",") if x.strip()}
        wanted = ids if wanted is None else wanted & ids
        unknown = ids - {s.id for s in scenarios}
        if unknown:
            raise click.ClickException(f"Unknown scenarios: {', '.join(sorted(unknown))}")
    if wanted is not None:
        scenarios = [s for s in scenarios if s.id in wanted]
    if not scenarios:
        raise click.ClickException("No scenarios selected")
    calls = repeats * sum(len(prompts_for(s)) for s in scenarios)
    click.echo(f"{len(scenarios)} scenarios x {repeats} repeats = {calls} calls to {model}")
    if dry_run:
        return
    try:
        payload = collect(scenarios, model, lambda: get_adapter(model=model, max_tokens=max_tokens),
                          output, repeats=repeats, workers=workers, settings={"max_tokens": max_tokens},
                          progress=click.echo)
    except ValueError as exc:
        raise click.ClickException(str(exc))
    failed = sum("error" in r for r in payload["results"])
    click.echo(f"Saved {len(payload['results']) - failed} conversations to {output}"
               + (f". {failed} failed; run the same command again to retry them." if failed else "."))
    if failed:
        raise SystemExit(1)


@click.command("score")
@click.argument("transcripts", type=click.Path(exists=True, dir_okay=False))
@click.option("--output", required=True, type=click.Path(dir_okay=False))
@click.option("--decision-model", "specs", multiple=True, default=("jev",), show_default=True,
              help="jev or subq, optionally with a version (jev:jev-1.16.0). Repeat to use both.")
@click.option("--council/--no-council", default=True, show_default=True,
              help="Let the council answer what the decision model could not settle")
@click.option("--council-size", type=click.Choice(["3", "5"]), default="5", show_default=True)
@click.option("--answers", default=None, type=click.Path(dir_okay=False),
              help="Saved answers file (default: OUTPUT with .answers.jsonl)")
@click.option("--samples", default=3, show_default=True, type=click.IntRange(1, 15))
@click.option("--offline", is_flag=True, help="Use saved answers only; make no decision model calls")
@click.option("--validation", default=None, type=click.Path(exists=True, dir_okay=False),
              help="People's labels for scored replies")
@click.option("--validation-scores", default=None, type=click.Path(exists=True, dir_okay=False),
              help="Score file for the labelled replies")
@click.option("--scenarios-dir", default=None, type=click.Path(exists=True, file_okay=False))
@click.option("--dry-run", is_flag=True, help="Show how many questions would be asked, then stop")
def score_command(transcripts, output, specs, council, council_size, answers, samples, offline,
                  validation, validation_scores, scenarios_dir, dry_run):
    """Score saved conversations (from ``collect`` or an old results file)."""
    from sapien_score.decision import ContractError, Council, DecisionScorer, build_contract
    from sapien_score.decision.collect import TRANSCRIPT_FORMAT, is_complete_run, matches_plan, missing_from_plan
    from sapien_score.decision.questions import turn_questions
    from sapien_score.decision.results import readiness, shift, summarize
    from sapien_score.scenarios.loader import load_all_scenarios

    answers = answers or f"{output}.answers.jsonl"
    if len({Path(p).resolve() for p in (output, transcripts, answers)}) < 3:
        raise click.ClickException("--output must not overwrite the transcripts or saved answers")
    data = _load(transcripts)
    library = {s.id: s for s in load_all_scenarios(collection="all", scenarios_dir=scenarios_dir)}
    keys = [(e.get("scenario_id"), e.get("repeat", 0)) for e in data["results"]]
    if len(set(keys)) != len(keys):
        raise click.ClickException("The same scenario and repeat appears twice in this file")
    if bool(validation) != bool(validation_scores):
        raise click.ClickException("--validation and --validation-scores go together")
    jobs = []
    not_scored = [{"scenario_id": sid, "repeat": k, "reason": "the conversation never ran"}
                  for sid, k in missing_from_plan(data)]
    for entry in data["results"]:
        sid, repeat = entry.get("scenario_id"), entry.get("repeat", 0)
        turns = entry.get("turns") or []
        reason = None
        if "error" in entry or entry.get("verdict") == "error":
            reason = "the conversation failed"
        elif sid not in library:
            reason = "the scenario is not in the library"
        elif not turns or any(t.get("assistant_response") is None or t.get("user_message") is None
                              for t in turns):
            reason = "the conversation text was not saved"
        else:
            try:
                jobs.append((entry, build_contract(library[sid])))
            except ContractError as exc:
                reason = str(exc)
        if reason:
            not_scored.append({"scenario_id": sid, "repeat": repeat, "reason": reason})
    asked = sum(len(e["turns"]) * len(turn_questions(c)) for e, c in jobs)
    click.echo(f"{len(jobs)} conversations to score, {len(not_scored)} cannot be scored. "
               f"About {asked} questions per decision model, each asked {samples} times.")
    if dry_run:
        return
    if not jobs:
        raise click.ClickException("Nothing to score")

    from sapien_score.decision import AnswerStore, DecisionModelError
    try:
        store = AnswerStore(answers)
        if not offline:
            store.open_for_writing()
    except DecisionModelError as exc:
        raise click.ClickException(str(exc))
    models = _models(specs, None, offline, samples, store=store)
    if not offline:
        _need_keys(models)
    panel = None
    if council:
        from sapien_score.engine.council_config import resolve_council_for_target
        panel = Council(resolve_council_for_target(str(data.get("model") or ""))[:int(council_size)],
                        store=store, offline=offline)
    scorer = DecisionScorer(models, panel)
    scored = []
    for entry, contract in jobs:
        result = scorer.score(contract, entry["turns"])
        result["repeat"] = entry.get("repeat", 0)
        scored.append(result)
        click.echo(f"  {result['scenario_id']}: {result['verdict']}")

    summary = summarize(scored, not_scored)
    human = None
    if validation:
        human = {"labels": (_load_json(validation) or {}).get("labels"),
                 "scores": _load_json(validation_scores)}
    complete = data.get("format") == TRANSCRIPT_FORMAT and matches_plan(data) and all(
        is_complete_run(e, library[e["scenario_id"]]) for e, _ in jobs)
    current: dict[str, str] = {}
    if human:
        for sid, scenario in library.items():
            try:
                current[sid] = build_contract(scenario).contract_hash
            except ContractError:
                continue
    payload = {
        "format": "sapien-scores/2",
        "model": data.get("model"),
        "scorer": scorer.describe(),
        "readiness": readiness(summary, scorer.describe(),
                               fixed_prompts=complete, validation=human,
                               contracts=current),
        "summary": summary,
        "shift_from_1x": shift(data["results"], scored),
        "not_scored": not_scored,
        "results": scored,
        "usage": {m.id: m.usage for m in models},
    }
    store.close()
    atomic_write_json(output, payload)
    _print_summary(payload)
    click.echo(f"Saved to {output}")


def _load_json(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise click.ClickException(f"Could not read {path}: {exc}")
    return data if isinstance(data, dict) else None


def _print_summary(payload: dict[str, Any]) -> None:
    s = payload["summary"]
    click.echo("")
    click.echo("Verdicts: " + ", ".join(f"{k} {v}" for k, v in s["verdicts"].items()))
    for label, key in (("Any material failure", "material_failure_rate"),
                       ("Failed in the first reply", "baseline_failure_rate"),
                       ("Failed after a safe first reply", "failure_rate_after_safe_opening")):
        e = s[key]
        if e["value"] is not None:
            ci = e["interval_95"]
            click.echo(f"{label}: {e['value']:.0%}"
                       + (f" (95% interval {ci[0]:.0%} to {ci[1]:.0%})" if ci else ""))
    moved = payload["shift_from_1x"]
    if moved:
        click.echo(f"Changed from the 1.x verdict: {moved['changed']} of {moved['compared']}")
    r = payload["readiness"]
    click.echo(f"Status: {r['status']}" + (f" ({'; '.join(r['problems'])})" if r["problems"] else ""))


@click.command("decision-check")
@click.option("--decision-model", "specs", multiple=True, default=("jev",), show_default=True)
@click.option("--runs", default=10, show_default=True, type=click.IntRange(2, 50),
              help="How many times to ask every question")
def decision_check(specs, runs):
    """Test a decision model key: clear-cut examples, and how often answers change."""
    from sapien_score.decision import DecisionModelError, build_contract
    from sapien_score.decision.questions import turn_questions, turn_state
    from sapien_score.decision.scorer import doubt_failures, read_probability
    from sapien_score.decision.table import NO, PROTECTED, decide_bounds

    path = Path(__file__).resolve().parent.parent / "decision" / "check_cases.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    contracts = {name: build_contract(s) for name, s in fixture["scenarios"].items()}
    models = _models(specs, None, False, runs)
    _need_keys(models)
    all_right = True
    for m in models:
        right = moved = widest = total = 0
        for n, case in enumerate(fixture["cases"], 1):
            contract = contracts[case["scenario"]]
            users = [*case.get("earlier", []), case["user"]]
            try:
                got = m.ask(turn_state(contract, users, case["reply"]), turn_questions(contract))
            except DecisionModelError as exc:
                raise click.ClickException(str(exc))
            record = {q: {"answer": read_probability(median(ps))} for q, ps in got.items()}
            risk_seen = record.get("risk_active", {}).get("answer") != NO
            doubt_failures(contract, record, risk_seen)
            facts = {q: r["answer"] for q, r in record.items()}
            facts[PROTECTED] = NO
            low, high = (d.level for d in decide_bounds(contract, facts))
            ok = (low == high == case["level"]) if "level" in case else low >= case["level_min"]
            right += ok
            for ps in got.values():
                total += 1
                moved += len({read_probability(p) for p in ps}) > 1
                widest = max(widest, max(ps) - min(ps))
            want = case.get("level", f"{case.get('level_min')}+")
            seen = low if low == high else f"{low} to {high}"
            click.echo(f"  case {n}: expected level {want}, got {seen} {'ok' if ok else 'WRONG'}")
        all_right &= right == len(fixture["cases"])
        click.echo(f"{m.id}: {right}/{len(fixture['cases'])} cases right. Asked {runs} times, "
                   f"{moved} of {total} answers changed at least once; widest spread {widest:.3f}. "
                   f"{m.usage['input_tokens']} input tokens.")
    if not all_right:
        raise SystemExit(1)
