"""Complete-claim selectors and their mathematical meanings for supported Missions."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ScientificTarget:
    project_id: str
    selector: str
    claim_id: str
    statement: str
    title: str
    a1_classification: str
    short_name: str
    single_review_intermediates: bool = False

    @property
    def truth_non_inference(self) -> str:
        return f"does not change canonical {self.short_name} truth"



RH = ScientificTarget(
    "project.riemann_hypothesis", "riemann_hypothesis", "claim.T-001",
    "Every nontrivial zero of the Riemann zeta function has real part one half.",
    "Riemann Hypothesis", "purported_complete_rh_proof_or_disproof", "RH",
)
BSD = ScientificTarget(
    "project.birch_swinnerton_dyer", "birch_swinnerton_dyer", "claim.BSD-RANK",
    "For every elliptic curve E over Q, the rank of E(Q) equals the order of vanishing of its Hasse–Weil L-function at s = 1.",
    "Birch and Swinnerton-Dyer conjecture", "purported_complete_target_proof_or_disproof", "BSD",
    single_review_intermediates=True,
)
COLLATZ = ScientificTarget(
    "project.collatz", "collatz", "claim.COLLATZ",
    "For every positive integer n, some nonnegative integer k satisfies T^k(n) = 1, "
    "where T(n) = n/2 for even n and T(n) = 3n + 1 for odd n.",
    "Collatz conjecture", "purported_complete_target_proof_or_disproof", "Collatz",
    single_review_intermediates=True,
)
TARGETS = (RH, BSD, COLLATZ)


def for_project(project_id: str) -> ScientificTarget:
    # Early RH stores and native Core fixtures retain their original identity.
    if project_id in ("project.rh", "riemann_hypothesis"):
        return RH
    for target in TARGETS:
        if target.project_id == project_id:
            return target
    raise ValueError(f"unsupported scientific target for project {project_id!r}")


def for_selector(selector: str) -> ScientificTarget:
    for target in TARGETS:
        if target.selector == selector:
            return target
    raise ValueError(f"unsupported complete-claim target {selector!r}")
