#!/usr/bin/env python3
"""Find two least sums of positive cubes. Compare two complete searches."""

import argparse
from collections import defaultdict
from itertools import combinations
import json
from math import gcd
from pathlib import Path

Pair = tuple[int, int]
Match = tuple[int, Pair, Pair, bool]


def shared_factors(left: Pair, right: Pair) -> list[dict]:
    return [
        {"bases": [x, y], "gcd": gcd(x, y)}
        for x, y in combinations(sorted(left + right), 2)
        if gcd(x, y) > 1
    ]


def group_pairs(limit: int) -> tuple[list[Match], int]:
    """Group every a < b by the integer a³ + b³."""
    groups = defaultdict(list)
    count = 0
    a = 1
    while a**3 + (a + 1)**3 <= limit:
        b = a + 1
        while (total := a**3 + b**3) <= limit:
            groups[total].append((a, b))
            count += 1
            b += 1
        a += 1

    matches = []
    for total, pairs in groups.items():
        # A sum with three representations would give three separate tests.
        for left, right in combinations(pairs, 2):
            matches.append((total, left, right, not shared_factors(left, right)))
    return sorted(matches), count


def reconstruct_fourth_base(limit: int) -> list[Match]:
    """Reconstruct c from c³ + d³ = a³ + b³, where c < a < b < d."""
    roots = {}
    n = 1
    while n * n * n < limit:
        roots[n * n * n] = n
        n += 1
    matches = []
    for d in range(4, n):
        for b in range(3, d):
            for a in range(2, b):
                total = a * a * a + b * b * b
                if total > limit:
                    break
                c = roots.get(total - d * d * d)
                if c is not None:
                    # Each new base must be coprime to all preceding bases.
                    ok = gcd(c, a) == gcd(c * a, b) == gcd(c * a * b, d) == 1
                    matches.append((total, (c, d), (a, b), ok))
    return sorted(matches)


def witness(match: Match) -> dict:
    total, left, right, _ = match
    return {"sum": total, "pairs": [list(left), list(right)]}


def investigate(limit: int) -> dict:
    matches, count = group_pairs(limit)
    if matches != reconstruct_fourth_base(limit):
        raise RuntimeError("The searches disagree on at least one match or its eligibility")
    eligible = [match for match in matches if match[3]]
    if not eligible:
        raise ValueError("No pairwise coprime witness in range. Larger sums remain open.")
    first = matches[0]
    return {
        "schema_version": "apeiros.cube-collisions.v1",
        "example_id": "cube-collisions",
        "status": "passed",
        "unrestricted": witness(first),
        "correction": {
            "condition": "Check all six pairwise gcds, including across representations.",
            "first_witness_conflicts": shared_factors(first[1], first[2]),
        },
        "pairwise_coprime": witness(eligible[0]),
        "coverage": {
            "max_sum_inclusive": limit,
            "positive_pairs_with_smaller_base_first": count,
            "equal_sum_pairings": len(matches),
            "pairwise_coprime_pairings": len(eligible),
            "searches_agree_on_all_pairings": True,
        },
    }


def equation(w: dict) -> str:
    (x, y), (a, b) = w["pairs"]
    return f"{w['sum']:,} = {x}^3 + {y}^3 = {a}^3 + {b}^3"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the reproducible report")
    args = parser.parse_args()
    problem = json.loads(Path(__file__).with_name("problem.json").read_text(encoding="utf-8"))
    result = investigate(problem["max_sum"])
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print("First repeated sum")
    print(" ", equation(result["unrestricted"]))
    print("Require every two of the four bases to be coprime.")
    for conflict in result["correction"]["first_witness_conflicts"]:
        x, y = conflict["bases"]
        print(f"  The first witness fails because gcd({x}, {y}) = {conflict['gcd']}.")
    print("First repeated sum under the stronger condition")
    print(" ", equation(result["pairwise_coprime"]))
    totals = result["coverage"]
    print(f"{totals['positive_pairs_with_smaller_base_first']:,} pairs checked through "
          f"{totals['max_sum_inclusive']:,}. Both searches agree on all "
          f"{totals['equal_sum_pairings']} matches and their eligibility.")


if __name__ == "__main__":
    main()
