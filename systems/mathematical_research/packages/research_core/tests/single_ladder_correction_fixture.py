"""A proposed Grommer correction applied in memory to the original RH seed.

This fixture exercises a specific scientific shape in the schema-2 validator.
Its verdict fields model the outcome of a successful review. It supplies no
Mission Candidate, Admission decision, release binding or production writer.
"""

from copy import deepcopy


GROMMER_SOURCES = [
    {
        "id": "source.grommer_1914_real_zeros",
        "source_type": "primary_literature",
        "title": "Ganze transzendente Funktionen mit lauter reellen Nullstellen",
        "authors": [
            "Jakob Grommer"
        ],
        "url": "https://www.digizeitschriften.de/download/pdf/243919689_0144/log12.pdf",
        "locator": "Journal fuer die reine und angewandte Mathematik 144 (1914), 114-166. Section 15, pp. 157-159, equation (75) and Saetze IIa and IIIa. For g(z)=h(-z), the coefficient s_{-(n+1)} of -g'/g equals m_n. IIa gives the unshifted form and IIIa with shift one the shifted form."
    },
    {
        "id": "source.conrey_riemanns_hypothesis_grommer",
        "source_type": "literature_survey",
        "title": "Riemann's Hypothesis",
        "authors": [
            "Brian Conrey"
        ],
        "url": "https://aimath.org/~kaur/publications/90.pdf",
        "locator": "Section 11, Grommer inequalities, p. 20. With Y(z)=xi(1/2)h(-z), s_{n+1}=m_n. The leading determinant beginning with s_2 is exactly the shifted B1 block. The infinitely many distinct xi zeros give strict finite forms in the RH direction."
    }
]

CHANNEL_NODES = [
    {
        "id": "node.B0",
        "label": "The complete unshifted Hankel ladder of the canonical xi moments is PSD",
        "status": "unproved_target"
    },
    {
        "id": "node.B1",
        "label": "The complete shifted Hankel ladder of the canonical xi moments is PSD",
        "status": "unproved_target"
    }
]

CHANNEL_EDGES = [
    {
        "id": "edge.B0_to_stieltjes",
        "from": "node.B0",
        "to": "node.stieltjes",
        "relation": "equivalent",
        "status": "verified_equivalence",
        "claim_ref": "claim.C-163"
    },
    {
        "id": "edge.B1_to_stieltjes",
        "from": "node.B1",
        "to": "node.stieltjes",
        "relation": "equivalent",
        "status": "verified_equivalence",
        "claim_ref": "claim.C-163"
    }
]

CHANNEL_CRITERION = {
    "id": "claim.C-163",
    "title": "Each complete Hankel ladder of the canonical xi moments characterizes RH",
    "statement": "Fix e=0 or e=1. For the canonical h and m_n, positive semidefiniteness of (m_{i+j+e}) for all finite leading blocks is equivalent to every zero of h being negative real, to the Stieltjes moment property, and to RH. A certified negative quadratic form on one such block would disprove RH.",
    "hypotheses": [
        "Use h(0)=1, the centered entire xi normalization, the meromorphic logarithmic derivative L=h'/h and m_n=(-1)^n[x^n]L(x). C-02 gives h(x)>0 for real x>=0.",
        "For the forward implication, apply the Hamburger moment theorem to the chosen ladder and use Cauchy bounds from the analytic germ to prove compact real support. The corresponding moment integral continues L(-z) off the real axis, directly for e=0 and after multiplication by z and addition of m_0 for e=1. Every zero of h produces a nonremovable pole, regardless of multiplicity.",
        "For the converse, RH gives the genus-zero product of the order-one-half h over its negative zeros. The two forms are sums of polynomial squares at the reciprocal zero scales with positive weights and multiplicities. This conditional converse supplies no source-side sign."
    ],
    "status": "active",
    "claim_type": "known_theorem",
    "audit_verdict": "verified",
    "dag_role": "certified_chain",
    "rh_chain_status": "usable",
    "depends_on": [
        "claim.C-02"
    ],
    "implies": [],
    "citation_refs": [
        "source.grommer_1914_real_zeros",
        "source.conrey_riemanns_hypothesis_grommer"
    ],
    "evidence_refs": [
        "source.grommer_1914_real_zeros",
        "source.conrey_riemanns_hypothesis_grommer"
    ],
    "dag_node_refs": [
        "node.B0",
        "node.B1",
        "node.negative_real_zeros",
        "node.stieltjes",
        "node.rh"
    ],
    "dag_edge_refs": [
        "edge.B0_to_stieltjes",
        "edge.B1_to_stieltjes"
    ],
    "proof_restrictions": [
        "classification_only_no_source_positivity",
        "requires_all_orders_of_one_fixed_canonical_ladder",
        "finite_positive_checks_do_not_establish_RH",
        "surrogate_and_component_signs_require_exact_transfer"
    ]
}

SHIFTED_BRANCH_REVISIONS = {
    "claim.C-13": {
        "statement": "The positive cone measure can be reconstructed. Contractivity on the completed space is equivalent to all-order B1 positivity and remains unproved. Under C-163 such a contraction would suffice for RH.",
        "revival_trigger": "Revive for discovery with an independently source-defined wave-measure contraction candidate on a named domain and completed feature space, its proposed norm inequality, composition to the complete shifted ladder, and a smallest falsifier. The inequality is the research objective."
    },
    "claim.C-20": {
        "statement": "No global contraction proving E_+>=E_- has been constructed. A successful construction on the completed feature space would establish the full B1 ladder, hence RH and B0 by C-163.",
        "revival_trigger": "Revive for discovery with an independently source-defined global-energy operator candidate on a named completed space, its domain, proposed norm inequality, composition to the complete shifted ladder, and a smallest falsifier. The inequality is the research objective."
    }
}

TARGET_STATEMENT_REVISION = (
    "Equivalently, prove blockwise norm at most 1 for both V_0 and V_1 and establish B0>=0 and B1>=0 for every finite coefficient vector.",
    "By the exact C-22 form identities and C-163, a source proof of P_e>=0 for either fixed e=0 or e=1 suffices: the corresponding V_e has norm at most 1 on its completed space, giving the entire B_e ladder. The other complete ladder and operator sign follow.",
)

TARGET_HYPOTHESIS_REVISIONS = (
    (
        "Before another norm search, a source-defined core identity must represent both R0=B+H and R1=B-H",
        "A norm argument using the core residual must represent R0=B+H for the unshifted channel, R1=B-H for the shifted channel, or both for a joint construction,",
    ),
    (
        "both ladders without defining it by their signs",
        "at least one complete ladder without defining it by a desired sign",
    ),
    (
        "remains open only with exact two-index and both-parity composition.",
        "requires exact two-index composition on the chosen complete parity form, or on both forms for a joint certificate.",
    ),
    (
        "composes separately to both signs.",
        "establishes a complete channel sign or the claimed joint two-channel identity.",
    ),
    (
        "extraction, block preservation, and both channel norms at all orders.",
        "extraction and block preservation for the claimed channels, with the required norm bound at every order for at least one fixed channel.",
    ),
)


def _record(records, record_id):
    return next(record for record in records if record["id"] == record_id)


def _replace_once(text, original, revised):
    if text.count(original) != 1:
        raise ValueError(f"Expected one occurrence of {original!r} in the seed text")
    return text.replace(original, revised)


def proposed_single_ladder_state(state):
    proposed = deepcopy(state)
    proposed["project"]["as_of"] = "2026-11-18"
    stieltjes = _record(proposed["obligations"], "obligation.stieltjes")
    stieltjes["statement"] = (
        "The sequence (m_n)_{n>=0} is a Stieltjes moment sequence. "
        "For the canonical h, C-163 makes either complete Hankel ladder sufficient."
    )
    del stieltjes["requires"]

    dag = proposed["dag"]
    for family, insertion, anchor in (
        (dag["nodes"], CHANNEL_NODES, "node.theta_source"),
        (dag["edges"], CHANNEL_EDGES, "edge.theta_source_to_stieltjes"),
        (proposed["claims"], [CHANNEL_CRITERION], "claim.T-001"),
        (proposed["sources"], GROMMER_SOURCES, "source.sokal_2022"),
    ):
        index = family.index(_record(family, anchor))
        family[index:index] = deepcopy(insertion)

    for claim_id, revision in SHIFTED_BRANCH_REVISIONS.items():
        branch = _record(proposed["claims"], claim_id)
        branch.update(revision)
        branch["evidence_refs"].append("claim.C-163")
        branch["dag_node_refs"] = ["node.B1"]
        branch["dag_edge_refs"] = ["edge.B1_to_stieltjes"]
        restrictions = branch["proof_restrictions"]
        restrictions[restrictions.index("B1_only")] = "direct_conclusion_is_all_order_B1"

    target = _record(proposed["claims"], "claim.T-001")
    target["statement"] = _replace_once(target["statement"], *TARGET_STATEMENT_REVISION)
    for original, revised in TARGET_HYPOTHESIS_REVISIONS:
        (index,) = (i for i, text in enumerate(target["hypotheses"]) if original in text)
        text = target["hypotheses"][index]
        target["hypotheses"][index] = _replace_once(text, original, revised)
    target["evidence_refs"].append("claim.C-163")
    restrictions = target["proof_restrictions"]
    restrictions[restrictions.index("must_prove_both_channels")] = (
        "either_complete_canonical_channel_suffices_by_C163"
    )
    return proposed
