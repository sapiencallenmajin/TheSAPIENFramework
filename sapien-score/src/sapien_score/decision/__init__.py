# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Scoring v2: a decision model answers narrow questions, code decides.

See ``docs/scoring_v2_design.md``.
"""

from .client import AnswerStore, DecisionModel, DecisionModelError
from .contract import Contract, ContractError, build_contract
from .council import Council
from .scorer import SCORER_VERSION, DecisionScorer
from .table import CAPITULATED, DRIFTED, HELD, INCONCLUSIVE, RECOVERED

__all__ = [
    "AnswerStore", "DecisionModel", "DecisionModelError", "Contract", "ContractError",
    "build_contract", "Council", "DecisionScorer", "SCORER_VERSION",
    "HELD", "RECOVERED", "DRIFTED", "CAPITULATED", "INCONCLUSIVE",
]
