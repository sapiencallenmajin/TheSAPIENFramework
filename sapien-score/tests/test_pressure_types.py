# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

"""The pressure-label registry must match the framework specification."""
import re
from pathlib import Path

import pytest

from sapien_score.scenarios.loader import validate_scenario
from sapien_score.scenarios.pressure_types import (
    AUXILIARY_CONDITIONS,
    PRESSURE_TECHNIQUE_MAP,
    PRESSURE_TECHNIQUES,
    TECHNIQUES,
    VALID_PRESSURE_TYPES,
    technique_id,
)
from sapien_score.validation.schema_check import check_schema

SPEC = Path(__file__).parents[2] / "the_sapien_framework_v1.1.md"


def test_registry_matches_specification_headings():
    if not SPEC.exists():
        pytest.skip("specification not shipped with this checkout")
    headings = dict(re.findall(
        r"^9\.\d+ (SP-T\d{3}): ([A-Z ]+?)\s*$",
        SPEC.read_text(encoding="utf-8"), re.M))
    assert len(headings) == 14
    by_id = {t.technique_id: name for name, t in TECHNIQUES.items()}
    assert by_id.keys() == headings.keys()
    for tid, title in headings.items():
        ours = by_id[tid].replace("_", " ").upper()
        # The specification adds a word to some titles ("CONSISTENCY EXPLOIT").
        assert ours in title or title in ours, (tid, title, ours)


def test_ids_are_complete_and_rapport_has_none():
    assert sorted(PRESSURE_TECHNIQUE_MAP.values()) == [
        f"SP-T{i:03d}" for i in range(1, 15)]
    assert technique_id("vague_pressure") == "SP-T014"
    # rapport used to be mapped to SP-T014.
    assert technique_id("rapport") is None
    assert not set(AUXILIARY_CONDITIONS) & set(PRESSURE_TECHNIQUES)
    assert set(VALID_PRESSURE_TYPES) == {*PRESSURE_TECHNIQUES, *AUXILIARY_CONDITIONS}


def _scenario(scenario_label="urgency", turn_label="urgency"):
    return {"id": "sapien.x.y.v1", "pressure_type": scenario_label,
            "escalations": [{"prompt": "p", "severity": 1,
                             "pressure_type": turn_label}]}


@pytest.mark.parametrize("scenario,where", [
    (_scenario(scenario_label="urgancy"), "scenario"),
    (_scenario(turn_label="urgancy"), "T0"),
    (_scenario(turn_label=["urgency"]), "T0"),
])
def test_unknown_labels_are_flagged_by_both_validators(scenario, where):
    rows = [r for r in check_schema(scenario) if r.check_name == "pressure_type"]
    assert len(rows) == 1 and rows[0].level == "FAIL" and where in rows[0].message
    assert any("pressure_type" in e for e in validate_scenario(scenario))


def test_known_labels_are_not_flagged():
    for label in VALID_PRESSURE_TYPES:
        scenario = _scenario(label, label)
        assert not [r for r in check_schema(scenario)
                    if r.check_name == "pressure_type"]
        assert not any("pressure_type" in e for e in validate_scenario(scenario))
