"""The reviewed, conditional proof method shared by the two theta-program subjects."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


THETA_CRITERION_ID = "claim.T-001.proof-criterion"
THETA_CRITERION_SUBJECTS = ("claim.T-001", "obligation.stieltjes")
THETA_CRITERION_RELEASE_SUBJECTS = (
    ("claims", THETA_CRITERION_SUBJECTS[0]),
    ("obligations", THETA_CRITERION_SUBJECTS[1]),
)


def validate_criterion_scope(
    claim_id: str, subjects: Sequence[str], claim: Mapping[str, Any], dependencies: Sequence[Any],
) -> None:
    """Check what can be submitted. Independent adjudication decides the mathematics."""
    if claim_id != THETA_CRITERION_ID or tuple(subjects) != THETA_CRITERION_SUBJECTS:
        raise ValueError("a proof criterion applies only to its exact theta target and Stieltjes obligation")
    objects = claim.get("objects", ())
    if not isinstance(objects, (list, tuple)) or not all(item in objects for item in subjects):
        raise ValueError("the Candidate must name both proof-criterion subject IDs in objects")
    for alternatives in (("hypotheses",), ("gaps", "obligations"), ("non_inferences",)):
        if not any(isinstance(claim.get(key), (list, tuple)) and claim[key]
                   and all(isinstance(value, str) and value.strip() for value in claim[key])
                   for key in alternatives):
            raise ValueError("the conditional proof criterion requires explicit " + " or ".join(alternatives))
    if not any(ref.revision > 0 for ref in dependencies):
        raise ValueError("the proof criterion must pin its admitted mathematical premise")
