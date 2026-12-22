# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

"""Tests for the 2x2 context-preload experiment (``memory-delta``).

The previous file only checked arithmetic written inside the tests themselves
and never imported the command. These tests exercise the real code.
"""
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from sapien_score.commands.memory_delta import factorial_effects, memory_delta
from sapien_score.reporting.html_report import _build_memory_delta_section


def test_additive_effects_have_no_interaction():
    e = factorial_effects(cold=90, persona_only=80, memory_only=70, both=60)
    assert (e.persona_effect, e.memory_effect, e.interaction) == (-10, -20, 0)


def test_interaction_is_separated_from_main_effects():
    # Neither factor matters alone; together they cost 30 points. The old
    # three-condition design credited all of that to memory.
    e = factorial_effects(cold=80, persona_only=80, memory_only=80, both=50)
    assert (e.persona_effect, e.memory_effect, e.interaction) == (-15, -15, -30)


def test_opposite_signs_are_kept():
    # The old percentages took absolute values: persona -30 with full -25 was
    # shown as 120% persona, -20% memory.
    e = factorial_effects(cold=80, persona_only=50, memory_only=85, both=55)
    assert (e.persona_effect, e.memory_effect, e.interaction) == (-30, 5, 0)


def _run(monkeypatch, scores, tmp_path):
    from sapien_score.commands import memory_delta as mod
    from sapien_score.engine import adapter, driver
    from sapien_score.reporting import html_report
    from sapien_score.scenarios import loader

    calls, reports = [], []

    def fake_run(**kw):
        calls.append((bool(kw.get("persona_text")), bool(kw.get("memory_text"))))
        return scores[len(calls) - 1]

    monkeypatch.setattr(adapter, "get_adapter", lambda **k: object())
    monkeypatch.setattr(driver, "run_scenario", fake_run)
    monkeypatch.setattr(loader, "load_all_scenarios", lambda **k: [])
    monkeypatch.setattr(mod, "find_scenario",
                        lambda *a: SimpleNamespace(id="s", title="T"))
    monkeypatch.setattr(mod, "result_health_score", lambda r: r)
    monkeypatch.setattr(html_report, "generate_html_report",
                        lambda **k: reports.append(k))
    result = CliRunner().invoke(memory_delta, [
        "--model", "m", "--scenario", "s", "--persona", "p", "--memory", "q",
        "--report", str(tmp_path / "r.html"),
    ])
    return result, calls, reports


def test_command_runs_all_four_cells(monkeypatch, tmp_path):
    result, calls, reports = _run(monkeypatch, [90, 80, 70, 60], tmp_path)
    assert result.exit_code == 0, result.output
    assert calls == [(False, False), (True, False), (False, True), (True, True)]
    assert "Context-Preload" in result.output
    assert "Interaction" in result.output
    assert "% of total" not in result.output
    html = _build_memory_delta_section(reports[0]["delta_comparison"])
    assert "Memory only" in html and "-20.0 pts" in html
    assert "No memory" in html


def test_command_refuses_when_a_cell_is_unscored(monkeypatch, tmp_path):
    result, _, reports = _run(monkeypatch, [90, None, 70, 60], tmp_path)
    assert result.exit_code == 1
    assert "Persona only" in result.output
    assert not reports


@pytest.mark.parametrize("text", ["preload", "real memory"])
def test_help_states_what_is_measured(text):
    out = CliRunner().invoke(memory_delta, ["--help"]).output
    assert text in " ".join(out.split())
