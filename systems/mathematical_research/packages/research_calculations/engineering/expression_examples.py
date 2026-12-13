"""Two independent uses of recurrence32 and direct checks of their numerical meaning."""

from math import comb
from struct import pack

from .expression import Program


def determinants(*, reuse=True):
    """Determinants of symmetric tridiagonal Toeplitz matrices over a composite ring."""
    diagonal = (0, 1, 7, 991, 0x80000000, 0xFFFFFFFF)
    off_diagonal = (2, 9, 0, 17, 3079, 0xFFFFFFFE)
    parameters = ((1, 0, 0, 0), (1, 0, 3, 5), (1, 0, 0xFFFFFFFF, 1))
    degree, modulus = 11, 1009 * 1013
    p = Program(lanes=len(diagonal), rounds=degree, modulus=modulus, columns=(diagonal, off_diagonal))
    d, e = p.columns[0] - p.s[2], p.columns[1] + p.s[3]
    # x holds the current principal determinant and y the preceding one.
    formula = p.finish(d*p.x - e*e*p.y, p.x)
    job = formula.job(parameters, reuse=reuse)

    # Direct expansion. A nonzero term has k disjoint adjacent transpositions.
    # The remaining degree-2k diagonal factors contribute d**(degree-2k).
    answers = []
    for _, _, shift, offset in parameters:
        for a, b in zip(diagonal, off_diagonal):
            value = sum(comb(degree-k, k) * (a-shift)**(degree-2*k) * (-(b+offset)**2)**k
                        for k in range(degree//2 + 1))
            answers.append(value % modulus)
    return job, pack(f"<{len(answers)}I", *answers)


def automata(*, reuse=True):
    """Total occupied sites over time on independent 32-site periodic binary rings."""
    seeds = (0, 1, 0x80000001, 0xABCD1234, 0x55555555, 0xFFFFFFFF)
    parameters = ((0, 0, 1, 1), (0xFFFFFFFE, 19, 32, 63), (5, 0xA98F, 7, 11))
    steps = 9
    p = Program(lanes=len(seeds), rounds=steps, columns=(seeds,))
    left, right = p.s[2:]
    state = p.choose(p.step == 0, p.columns[0] ^ p.y, p.y)
    clockwise = (state << left) | (state >> -left)
    counter = (state >> right) | (state << -right)
    active = clockwise ^ counter
    job = p.finish(p.x + p.popcount(active), active).job(parameters, reuse=reuse)

    # Direct check with sets of site indices, without word rotations or popcount.
    answers = []
    for initial, mask, left, right in parameters:
        for seed in seeds:
            sites = {i for i in range(32) if (seed ^ mask) & (1 << i)}
            count = initial
            for _ in range(steps):
                sites = {(i + left) % 32 for i in sites} ^ {(i - right) % 32 for i in sites}
                count += len(sites)
            answers.append(count % 2**32)
    return job, pack(f"<{len(answers)}I", *answers)
