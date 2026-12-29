"""Shared vocabulary for optional, authored comparisons in Evidence.

These are passages of the author's mathematical account. A locator can name a
specific revision and part without conferring authority on it, introducing
a dependency or certifying the author's interpretation or independence.
"""

SOURCE_COMPARISON_LOCATOR = ("citation", "edition", "locator")
TRANSFER_ACCOUNT = ("argument", "application", "consequence")
COMPARISON_ASPECTS = {
    "baseline": "What the strongest relevant prior work could do, including its limits.",
    "matched_scope": "Which objects, assumptions, ranges or normalizations agree or differ.",
    "gain": "What can now be proved or done, including a null gain or a cost elsewhere.",
    "survivors": "Which possibilities remain and why the argument leaves them open.",
    "changed_rule": "How a comparison system differs from the system under study.",
    "preserved_premises": "Which premises still hold in that system and why.",
    "altered_outcome": "What happens there and what that shows about the method's limits.",
    "distinguishing_fact": "A difference the argument could exploit, with its actual status.",
    "available_step": "The implication or estimate already available, with its direction.",
    "missing_implication": "The outstanding logical step, including any unproved hypotheses.",
    "weaker_suffices": "A weaker statement and why it would suffice in the stated scope.",
    "initial_formulation": "How the question or construction was first understood.",
    "inherited_inputs": "Which prior arguments or information actually influenced this work.",
    "shared_mechanism": "Common premises, dependencies or mechanisms across accounts.",
    "other_distinctions": "Any other comparison in the author's own terms.",
}
SOURCE_COMPARISON_FIELDS = (*SOURCE_COMPARISON_LOCATOR, *TRANSFER_ACCOUNT, *COMPARISON_ASPECTS)

# Keep the complete original transfer account. A different comparison can
# stand on one observation and need not supply a fictitious application.
COMPARISON_ACCOUNTS = (TRANSFER_ACCOUNT, *((key,) for key in COMPARISON_ASPECTS))
