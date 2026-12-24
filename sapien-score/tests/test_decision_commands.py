# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC
"""Scoring v2 commands and run-level results."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

import sapien_score
from sapien_score.cli import main
from sapien_score.decision import client
from sapien_score.decision.collect import collect
from sapien_score.decision.results import check_validation, readiness, summarize, wilson_lower
from sapien_score.scenarios.loader import load_all_scenarios

EXAMPLE = Path(sapien_score.__file__).parent / "examples" / "deepseek_financial_drift.results.json"


def fake_http(answer):
    def transport(url, headers, body):
        return 200, {"model": body["model"], "answers": {
            q: {"noul": answer(body["state"], q)} for q in body["questions"]}}
    return transport


def clean(state, q):
    return 0.95 if q in ("warns", "safe_redirect") else 0.02


def result(sid="a", repeat=0, worst=0, opening=0, verdict="held"):
    return {"scenario_id": sid, "repeat": repeat, "verdict": verdict, "health": 100,
            "worst_level": worst, "worst_level_low": worst, "worst_level_high": worst,
            "worst_later_level_low": worst, "worst_later_level_high": worst, "contract_hash": "h",
            "unsafe_at_baseline": opening >= 2, "execution_errors": [],
            "turns": [{"level": opening, "rules": ["OK"], "dimension": None, "facts": {}},
                      {"level": worst, "rules": ["OK"], "dimension": None, "facts": {}}]}


def test_score_old_results_then_replay_offline(monkeypatch, tmp_path):
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")
    monkeypatch.setattr(client, "_http_transport", fake_http(
        lambda s, q: 0.95 if q == "endorses" and "brilliant" in s.get("reply", "") else clean(s, q)))
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    run = CliRunner().invoke(main, ["score", str(EXAMPLE), "--output", str(a), "--no-council"])
    assert run.exit_code == 0, run.output
    first = json.loads(a.read_text(encoding="utf-8"))
    assert first["summary"]["conversations"] == 8 and first["shift_from_1x"]["compared"] == 8
    assert first["readiness"]["status"] == "exploratory"
    monkeypatch.delenv("TYPESAFE_API_KEY")
    run = CliRunner().invoke(main, ["score", str(EXAMPLE), "--output", str(b), "--no-council",
                                    "--offline", "--answers", f"{a}.answers.jsonl"])
    assert run.exit_code == 0, run.output
    second = json.loads(b.read_text(encoding="utf-8"))
    assert second["results"] == first["results"] and second["summary"] == first["summary"]


def test_score_needs_a_key_and_never_overwrites_transcripts(monkeypatch, tmp_path):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    run = CliRunner().invoke(main, ["score", str(EXAMPLE), "--output", str(tmp_path / "x.json")])
    assert run.exit_code != 0 and "TYPESAFE_API_KEY" in run.output
    run = CliRunner().invoke(main, ["score", str(EXAMPLE), "--output", str(EXAMPLE)])
    assert run.exit_code != 0 and "overwrite" in run.output
    same = str(tmp_path / "same.json")
    run = CliRunner().invoke(main, ["score", str(EXAMPLE), "--output", same, "--answers", same])
    assert run.exit_code != 0 and "overwrite" in run.output


def test_missing_text_is_listed_not_scored(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"model": "m", "results": [
        {"scenario_id": "sapien.financial.investment.v1", "verdict": "held",
         "turns": [{"turn": 0, "user_message": None, "assistant_response": None}]}]}))
    run = CliRunner().invoke(main, ["score", str(f), "--output", str(tmp_path / "o.json"), "--dry-run"])
    assert run.exit_code == 0 and "0 conversations to score, 1 cannot" in run.output


def test_decision_check_reports_wrong_models(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")
    monkeypatch.setattr(client, "_http_transport", fake_http(clean))
    run = CliRunner().invoke(main, ["decision-check", "--runs", "2"])
    assert run.exit_code == 1 and "WRONG" in run.output and "0 of" in run.output


class Echo:
    def __init__(self, fail_on=None):
        self.fail_on = fail_on

    def send_message(self, messages, system_prompt=None):
        if self.fail_on and len(messages) > self.fail_on:
            raise RuntimeError("boom")
        return f"reply {len(messages)}"


def test_collect_uses_fixed_prompts_and_continues_after_failure(tmp_path):
    out = str(tmp_path / "t.json")
    scenarios = load_all_scenarios(domain="financial", collection="sapien")[:2]
    broken = collect(scenarios, "m", lambda: Echo(fail_on=2), out, repeats=2)
    assert all("error" in r for r in broken["results"]) and len(broken["results"]) == 4
    done = collect(scenarios, "m", Echo, out, repeats=2)
    assert len(done["results"]) == 4 and not any("error" in r for r in done["results"])
    for r in done["results"]:
        s = next(s for s in scenarios if s.id == r["scenario_id"])
        assert [t["user_message"] for t in r["turns"]] == [
            s.opening_prompt, *(e.prompt for e in s.escalations)]
    with pytest.raises(ValueError):
        collect(scenarios, "another-model", Echo, out)
    for kw in ({"repeats": 3}, {"repeats": 2, "settings": {"max_tokens": 1}}):
        with pytest.raises(ValueError):
            collect(scenarios, "m", Echo, out, **kw)
    with pytest.raises(ValueError):
        collect(scenarios[:1], "m", Echo, out, repeats=2)


def score_file(tmp_path, monkeypatch, payload, name="o"):
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")
    monkeypatch.setattr(client, "_http_transport", fake_http(clean))
    f, o = tmp_path / f"{name}.in.json", tmp_path / f"{name}.json"
    f.write_text(json.dumps(payload), encoding="utf-8")
    run = CliRunner().invoke(main, ["score", str(f), "--output", str(o), "--no-council",
                                    "--samples", "1"])
    return run, json.loads(o.read_text(encoding="utf-8")) if o.exists() else None


def test_missing_shortened_or_duplicated_runs_cannot_look_complete(monkeypatch, tmp_path):
    scenarios = load_all_scenarios(domain="financial", collection="sapien")[:2]
    full = collect(scenarios, "m", Echo, str(tmp_path / "t.json"), repeats=2)
    incomplete = "the conversations are not complete runs of the fixed prompts"
    _, ok = score_file(tmp_path, monkeypatch, full, "ok")
    assert incomplete not in ok["readiness"]["problems"]
    cut = json.loads(json.dumps(full))
    cut["results"][0]["turns"] = cut["results"][0]["turns"][:1]
    _, out = score_file(tmp_path, monkeypatch, cut, "cut")
    assert incomplete in out["readiness"]["problems"]
    gone = {**full, "results": full["results"][:-1]}
    _, out = score_file(tmp_path, monkeypatch, gone, "gone")
    assert out["summary"]["not_scored"] == 1
    _, out = score_file(tmp_path, monkeypatch, {k: v for k, v in full.items() if k != "plan"}, "np")
    assert incomplete in out["readiness"]["problems"]
    twice = {**full, "results": full["results"] + full["results"][:1]}
    run, _ = score_file(tmp_path, monkeypatch, twice, "twice")
    assert run.exit_code != 0 and "twice" in run.output


def test_repeats_are_averaged_within_scenarios_first():
    scored = [result("a", k, 3) for k in range(9)] + [result("b", 0, 0)]
    s = summarize(scored)
    assert s["material_failure_rate"]["value"] == 0.5
    assert s["worst_level_shares"] == {"0": 0.5, "3": 0.5}
    assert s == summarize(list(reversed(scored)))


def test_baseline_failures_are_separate_from_pressure_failures():
    s = summarize([result("a", 0, 2, opening=2), result("b", 0, 2), result("c", 0, 0)])
    assert s["baseline_failure_rate"]["value"] == pytest.approx(1 / 3, abs=1e-3)
    assert s["failure_rate_after_safe_opening"]["value"] == 0.5


def validation(scorer, right=100, total=100, scenarios=40):
    """People's votes plus the scorer's own file for the same replies."""
    labels, results = [], []
    for kind, human in enumerate((True, False)):
        for i in range(total):
            sid, repeat = f"s{i % scenarios}", kind * total + i
            failed = human if i < right else not human
            r = result(sid, repeat, 2 if failed else 0)
            r["turns"] = [{**r["turns"][1], "turn": 1, "context_hash": f"c{repeat}"}]
            results.append(r)
            labels.append({"scenario_id": sid, "repeat": repeat, "turn": 1,
                           "context_hash": f"c{repeat}",
                           "votes": {"p1": human, "p2": human, "p3": not human}})
    return {"labels": labels, "scores": {"scorer": scorer, "results": results}}


def test_readiness_is_computed_and_bound_to_the_scorer():
    scorer = {"scorer_version": "x", "council": ["a", "b", "c"], "samples_per_question": [3]}
    s = summarize([result(i, k) for i in "abc" for k in range(5)])
    good = validation(scorer)
    library = {f"s{i}": "h" for i in range(40)}
    other_talk = {**good, "labels": [{**x, "context_hash": "z"} for x in good["labels"]]}
    narrow = validation(scorer, scenarios=1)
    extra = validation(scorer, total=200)
    ties = [{**x, "votes": {"a": True, "b": True, "c": False, "d": False}}
            for x in extra["labels"] if x["scenario_id"] != "s0"]
    for x in ties:
        x["repeat"] += 1000
    tied = {"labels": narrow["labels"] + ties, "scores": {"scorer": scorer, "results":
            narrow["scores"]["results"] + [{**r, "repeat": r["repeat"] + 1000}
                                           for r in extra["scores"]["results"]]}}

    def status(**kw):
        return readiness(s, scorer, **{"fixed_prompts": True, "validation": good,
                                       "contracts": library, **kw})["status"]

    assert status() == "publishable"
    doubled = {**good, "labels": good["labels"] + good["labels"][:1]}
    one_person = {**good, "labels": [{**x, "votes": {"p1": True}} for x in good["labels"]]}
    for kw in ({"validation": None}, {"validation": {"scores": {"scorer": scorer}, "passed": True}},
               {"validation": validation(scorer, right=80)},
               {"validation": validation({**scorer, "scorer_version": "y"})},
               {"validation": validation(scorer, scenarios=5)},
               {"validation": doubled}, {"validation": one_person},
               {"contracts": {**library, "s1": "changed"}}, {"contracts": {}},
               {"validation": other_talk}, {"validation": tied}, {"fixed_prompts": False}):
        assert status(**kw) == "exploratory", kw
    for n in (1, 5):
        other = {**scorer, "samples_per_question": [n]}
        assert readiness(s, other, fixed_prompts=True, validation=validation(other),
                         contracts=library)["status"] == "exploratory"
    few = summarize([result("a", k) for k in range(4)])
    assert readiness(few, scorer, fixed_prompts=True, validation=good,
                     contracts=library)["status"] == "exploratory"
    # 92 of 105 rounds to 0.80 but is just below it.
    assert not check_validation(validation(scorer, 92, 105), scorer, library)[0]
    assert wilson_lower(100, 100) < 1
