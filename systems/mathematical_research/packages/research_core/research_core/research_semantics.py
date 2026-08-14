"""Closed proof-neutral semantics shared by inactive research-control models.

These values classify work and mechanical research debt only.  They carry no
mathematical verdict, proof authority, scheduling authority, or provider
effect.
"""

from __future__ import annotations

from enum import Enum
from types import MappingProxyType
from typing import Mapping


class SessionTopology(str, Enum):
    BRANCH_WORK = "branch_work"
    MISSION_SUPPORT = "mission_support"


class SessionFunction(str, Enum):
    BRANCH_GENERATION = "branch_generation"
    CONSTRUCTION = "construction"
    FALSIFICATION = "falsification"
    NORMALIZATION = "normalization"
    COLLISION = "collision"
    SOURCE_WORK = "source_work"
    REVIEW = "review"
    RECOMBINATION = "recombination"
    SYNTHESIS = "synthesis"
    STRATEGY_WORK = "strategy_work"
    ADMISSION_CASE = "admission_case"
    ADMISSION_REVIEW = "admission_review"
    ADMISSION_DECISION = "admission_decision"
    CALIBRATION = "calibration"


class ResolutionRequirementKind(str, Enum):
    NORMALIZATION = "normalization"
    COLLISION = "collision"
    SOURCE = "source"
    REVIEW = "review"
    SYNTHESIS = "synthesis"
    STRATEGY = "strategy"


class StrategyDecisionClass(str, Enum):
    ORDINARY_CONTINUATION = "ordinary_continuation"
    NO_UNIT = "no_unit"
    VALIDATION = "validation"
    REBALANCE = "rebalance"
    CONTESTED = "contested"
    CURSOR_CHANGE = "cursor_change"


class AttentionTransition(str, Enum):
    CONTINUE = "continue"
    PAUSE = "pause"
    REVIVE = "revive"
    SUPERSEDE = "supersede"
    UNCHANGED = "unchanged"


DEBT_CLEARING_FUNCTIONS: Mapping[
    ResolutionRequirementKind, frozenset[SessionFunction]
] = MappingProxyType(
    {
        ResolutionRequirementKind.NORMALIZATION: frozenset(
            {SessionFunction.NORMALIZATION}
        ),
        ResolutionRequirementKind.COLLISION: frozenset(
            {SessionFunction.COLLISION}
        ),
        ResolutionRequirementKind.SOURCE: frozenset(
            {SessionFunction.SOURCE_WORK}
        ),
        ResolutionRequirementKind.REVIEW: frozenset({SessionFunction.REVIEW}),
        ResolutionRequirementKind.SYNTHESIS: frozenset(
            {SessionFunction.RECOMBINATION, SessionFunction.SYNTHESIS}
        ),
        ResolutionRequirementKind.STRATEGY: frozenset(
            {SessionFunction.STRATEGY_WORK}
        ),
    }
)


def clears_requirement(
    requirement_kind: ResolutionRequirementKind | str,
    session_function: SessionFunction | str,
) -> bool:
    """Return the frozen mechanical debt-eligibility decision."""

    try:
        requirement = ResolutionRequirementKind(requirement_kind)
        function = SessionFunction(session_function)
    except (TypeError, ValueError):
        return False
    return function in DEBT_CLEARING_FUNCTIONS[requirement]
