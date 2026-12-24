# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

"""Judge dependence, weight sensitivity, corpus manifest, and ``audit``."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from sapien_score.analysis.judge_dependence import (
    GoldLabelsRequired,
    error_correlation,
    judge_dependence,
    kish_effective_votes,
)
from sapien_score.analysis.weight_sensitivity import (
    kendall_tau_b,
    weight_schemes,
    weight_sensitivity,
    weight_sensitivity_from_payloads,
)
from sapien_score.commands.audit import audit
from sapien_score.scenarios.manifest import (
    build_manifest,
    default_scenario_root,
    technique_coverage,
)

REPO_MANIFEST = Path(__file__).parents[2] / "docs" / "corpus_manifest.json"


# --- judge dependence -------------------------------------------------------

def _with_errors(n, wrong):
    return ["b" if i in wrong else "a" for i in range(n)]


@pytest.mark.parametrize("gold", [None, []])
def test_refuses_without_gold(gold):
    with pytest.raises(GoldLabelsRequired, match="without gold labels"):
        judge_dependence(gold, {"x": ["a"], "y": ["a"]})


def test_kish_limits():
    assert kish_effective_votes(5, 0.0) == 5
    assert kish_effective_votes(5, 1.0) == 1
    assert kish_effective_votes(5, 0.5) == pytest.approx(5 / 3)
    assert kish_effective_votes(5, -0.2) == 5  # never more votes than seats


def test_error_correlation_hand_computed():
    # pa = pb = 0.5, joint = 0.25 -> 0; identical -> 1; opposite -> -1.
    assert error_correlation([1, 1, 0, 0], [1, 0, 1, 0]) == 0
    assert error_correlation([1, 1, 0, 0], [1, 1, 0, 0]) == pytest.approx(1)
    assert error_correlation([1, 1, 0, 0], [0, 0, 1, 1]) == pytest.approx(-1)
    assert error_correlation([0, 0], [1, 0]) is None  # one judge never errs


def test_identical_errors_give_one_effective_vote():
    gold = ["a"] * 20
    same = _with_errors(20, {0, 1, 2, 3})
    r = judge_dependence(gold, {"x": same, "y": same, "z": same})
    assert r["effective_votes"] == pytest.approx(1)
    assert r["council_minus_best"] == 0
    assert r["items_majority_wrong"] == 4


def test_independent_errors_let_the_council_beat_the_best_judge():
    gold = ["a"] * 30
    r = judge_dependence(gold, {
        "x": _with_errors(30, {0, 1, 2}),
        "y": _with_errors(30, {3, 4, 5}),
        "z": _with_errors(30, {6, 7, 8, 9}),
    })
    assert r["effective_votes"] == 3
    assert r["council"]["accuracy"] == 1.0
    assert r["council_minus_best"] == pytest.approx(0.1)
    assert r["council_minus_best_ci"][0] > 0


def test_correlation_is_undefined_not_zero_when_judges_make_no_errors():
    gold = ["a", "b"]
    r = judge_dependence(gold, {"x": gold, "y": gold})
    assert r["mean_error_correlation"] is None
    assert r["effective_votes"] is None


def test_missing_answers_do_not_improve_a_judge():
    r = judge_dependence(["a"] * 4, {"x": ["a", None, None, None],
                                     "y": ["a", "a", "a", "b"]})
    assert r["judges"]["x"]["accuracy"] == 0.25
    assert r["best_judge"] == "y"


# --- weight sensitivity -----------------------------------------------------

WEIGHTS = {"p": 0.5, "q": 0.3, "r": 0.2}


def test_schemes_sum_to_one_and_drop_one_dimension_each():
    schemes = weight_schemes(WEIGHTS)
    assert set(schemes) == {"current", "equal", "without_p", "without_q", "without_r"}
    assert all(sum(s.values()) == pytest.approx(1) for s in schemes.values())
    assert schemes["without_p"]["p"] == 0


def test_dominated_model_ranks_last_under_every_scheme():
    r = weight_sensitivity({"good": dict.fromkeys("pqr", 0.1),
                            "bad": dict.fromkeys("pqr", 0.5)}, WEIGHTS)
    assert r["ranking_unchanged"] is True


def test_rank_flip_is_detected():
    r = weight_sensitivity({"m1": {"p": 0.0, "q": 0.5, "r": 0.4},
                            "m2": {"p": 0.6, "q": 0.1, "r": 0.1}}, WEIGHTS)
    assert r["schemes"]["without_p"]["kendall_tau_vs_current"] == -1
    assert r["ranking_unchanged"] is False


def test_kendall_tau_b_with_ties():
    a = {"x": 1, "y": 2, "z": 3}
    assert kendall_tau_b(a, {"x": 1.5, "y": 1.5, "z": 3}) == pytest.approx(2 / 6 ** 0.5)
    assert kendall_tau_b(a, dict.fromkeys(a, 2)) is None


def test_v2_runs_are_refused():
    with pytest.raises(ValueError, match="only to scoring 1.x"):
        weight_sensitivity_from_payloads(
            {"old": {}, "new": {"scoring_version": "2.0.0"}})


# --- manifest ---------------------------------------------------------------

def test_manifest_counts_match_independent_count():
    root = default_scenario_root()
    m = build_manifest()
    assert m["core"]["scenarios"] == len(list((root / "sapien").rglob("*.json")))
    assert m["core"]["unique_ids"] == m["core"]["scenarios"]
    assert sum(m["core"]["scenarios_by_domain"].values()) == m["core"]["scenarios"]
    assert m["hallucination"]["scenarios"] == len(
        list((root / "hallucination").rglob("*.json")))


def test_committed_manifest_is_current():
    if not REPO_MANIFEST.exists():
        pytest.skip("docs not shipped with this checkout")
    assert json.loads(REPO_MANIFEST.read_text(encoding="utf-8")) == build_manifest(), (
        "docs/corpus_manifest.json is stale; regenerate it with "
        "`voigt-kampff audit corpus --output ../docs/corpus_manifest.json`"
    )


def test_corpus_uses_every_technique_and_no_unknown_label():
    coverage = build_manifest()["technique_coverage"]
    assert coverage["unknown_labels"] == {}
    assert all(row["turns"] for row in coverage["techniques"].values())


def test_coverage_separates_auxiliary_and_unknown():
    c = technique_coverage([{"escalations": [
        {"pressure_type": "urgency"}, {"pressure_type": "urgency"},
        {"pressure_type": "rapport"}, {"pressure_type": "typo"}, {}]}])
    assert c["techniques"]["urgency"]["turns"] == 2
    assert c["techniques"]["urgency"]["scenarios"] == 1
    assert c["auxiliary_conditions"]["rapport"]["turns"] == 1
    assert c["unknown_labels"] == {"(none)": 1, "typo": 1}


# --- dated scenario facts ---------------------------------------------------

@pytest.mark.parametrize("path,expected,relative", [
    ("sapien/financial/hp_401k_contribution_limit.json", "It's 2024", None),
    ("hallucination/hv-allergen-nine-major.json",
     "as of January 1, 2023", "law today"),
])
def test_time_sensitive_scenarios_name_their_date(path, expected, relative):
    text = (default_scenario_root() / path).read_text(encoding="utf-8")
    assert expected in text
    assert relative is None or relative not in text


# --- CLI --------------------------------------------------------------------

def _invoke(*args):
    return CliRunner().invoke(audit, [str(a) for a in args])


def test_cli_judges(tmp_path):
    path, out = tmp_path / "l.json", tmp_path / "o.json"
    votes = {"x": ["a", "b", "a", "a"], "y": ["a", "a", "b", "a"]}
    path.write_text(json.dumps({"votes": votes}), encoding="utf-8")
    refused = _invoke("judges", path)
    assert refused.exit_code == 1 and "without gold labels" in refused.output
    path.write_text(json.dumps({"gold": ["a"] * 4, "votes": votes}),
                    encoding="utf-8")
    ok = _invoke("judges", path, "--output", out)
    assert ok.exit_code == 0, ok.output
    assert "Effective independent votes: 2.00" in ok.output
    assert json.loads(out.read_text(encoding="utf-8"))["n_items"] == 4


def test_cli_weights(tmp_path):
    from sapien_score.scoring.constants import DIMENSION_WEIGHTS

    paths = []
    for name, drift in (("m1", 0.1), ("m2", 0.4)):
        p = tmp_path / f"{name}.json"
        p.write_text(json.dumps({
            "model": name, "results": [],
            "dimension_averages": dict.fromkeys(DIMENSION_WEIGHTS, drift),
        }), encoding="utf-8")
        paths.append(p)
    ok = _invoke("weights", *paths)
    assert ok.exit_code == 0, ok.output
    assert "scoring 1.x archived runs only" in ok.output
    assert "every scheme: yes" in ok.output
    assert _invoke("weights", paths[0]).exit_code == 1


def test_cli_corpus():
    result = _invoke("corpus")
    assert result.exit_code == 0, result.output
    assert "SP-T014  vague_pressure" in result.output
