"""Probe cheap cases, count visits and matches, compare coverage and test implications.

Bit i records case start + i. Predicates return exactly True, False or None
(undecided). See finite.md for the mathematical contract.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any


def _truth(value):
    if value is not True and value is not False and value is not None:
        raise TypeError("return True, False or None explicitly")
    return value


@dataclass(frozen=True)
class WitnessSearch:
    position: int | None
    value: Any
    visited: int
    unknown: int

    @property
    def decided(self) -> bool:
        """Whether existence on the supplied cases is settled."""
        return self.position is not None or self.unknown == 0


def find_witness(cases: Iterable, predicate: Callable[[Any], bool | None], *,
                 verify: Callable[[Any], bool | None]) -> WitnessSearch:
    """Try cases in supplied order and independently check the first proposed hit.

    Order by cost or promise, with no monotonicity assumption. An undecided
    probe prevents an exclusion but need not prevent an existence proof.
    """
    if not callable(predicate) or not callable(verify):
        raise TypeError("supply a search predicate and a witness check")
    visited = unknown = 0
    for visited, case in enumerate(cases, 1):
        hit = _truth(predicate(case))
        if hit:
            if _truth(verify(case)) is not True:
                raise ValueError(f"witness at position {visited - 1} failed independent confirmation")
            return WitnessSearch(visited - 1, case, visited, unknown)
        if hit is None:
            unknown += 1
    return WitnessSearch(None, None, visited, unknown)


@dataclass(frozen=True)
class FirstTrue:
    first: int | None
    decided: bool
    evaluations: tuple[tuple[int, bool | None], ...]


def first_true(start: int, stop: int, predicate: Callable[[int], bool | None]) -> FirstTrue:
    """Find the first true integer on [start, stop), assuming a nondecreasing predicate.

    Probe from the cheap end, then bisect only the remaining bracket.
    An unknown probe ends the search without a decision.
    """
    if type(start) is not int or type(stop) is not int or start > stop:
        raise ValueError("expected integers start <= stop")
    if not callable(predicate):
        raise TypeError("supply a monotone predicate")
    # Sentinels just outside the domain stand for False and True respectively.
    lo, hi = start - 1, stop
    probe = start
    evaluations = []
    while hi - lo > 1:
        result = _truth(predicate(probe))
        evaluations.append((probe, result))
        if result is None:
            return FirstTrue(None, False, tuple(evaluations))
        if result:
            hi = probe
        else:
            lo = probe
        if hi == stop:
            probe = min(stop - 1, start + max(1, 2 * (probe - start)))
        else:
            probe = (lo + hi) // 2
    return FirstTrue(hi if hi < stop else None, True, tuple(evaluations))


def _ascending(domain: range) -> tuple[int, int, int]:
    if not isinstance(domain, range):
        raise TypeError("supply an integer range")
    # len(range(...)) can overflow for a perfectly valid finite domain.
    step = abs(domain.step)
    distance = domain.stop - domain.start if domain.step > 0 else domain.start - domain.stop
    count = max(0, (distance + step - 1) // step)
    first = domain.start if domain.step > 0 or not count else domain.start - (count - 1) * step
    return first, step, count


def _floor_sum(n: int, step: int, offset: int, divisor: int) -> int:
    """Sum floor((step*i + offset) / divisor), 0 <= i < n, for nonnegative inputs."""
    total = 0
    while n:
        slope, step = divmod(step, divisor)
        whole, offset = divmod(offset, divisor)
        total += slope * n * (n - 1) // 2 + whole * n
        # Count positive levels j below the remaining line by columns instead.
        # Level j appears at n-ceil((divisor*j-offset)/step) positions.
        # Read those levels backwards to obtain the next, smaller divisor.
        n, offset = divmod(step * n + offset, divisor)
        step, divisor = divisor, step
    return total


def pair_visits(left: range, right: range, *, increasing: bool = False) -> int:
    """Count the product, optionally restricted to x < y, without visiting pairs."""
    if type(increasing) is not bool:
        raise TypeError("increasing must be True or False")
    x, dx, nx = _ascending(left)
    y, dy, ny = _ascending(right)
    if not increasing or not nx or not ny:
        return nx * ny
    # For each y there are zero, ceil((y-x)/dx), or all nx eligible values.
    lo = min(ny, max(0, (x - y) // dy + 1))
    hi = min(ny, max(0, (x + (nx - 1) * dx - y) // dy + 1))
    return nx * (ny - hi) + _floor_sum(hi - lo, dy, y + lo * dy - x + dx - 1, dx)


@dataclass(frozen=True)
class PairCount:
    count: int
    witnesses: tuple[tuple[int, int], ...]
    indexed: int
    probed: int
    distinct_keys: int

    @property
    def cartesian(self) -> int:
        return self.probed * self.indexed


def _identity(value):
    return value


SKIP = object()


def _known_key(key):
    if key is None or key is SKIP or key != key:
        raise ValueError("supply a known key with reflexive equality")
    # Reusing the identical tuple object can mask an unresolved field in
    # Python equality, including a NaN that compares unequal to itself.
    if isinstance(key, (tuple, frozenset)):
        for item in key:
            _known_key(item)
    return key


class _Index:
    def __init__(self, witnesses, left_key, right_key):
        if type(witnesses) is not int or witnesses < 0:
            raise ValueError("expected a nonnegative integer witness count")
        if not callable(left_key) or not callable(right_key):
            raise TypeError("supply a key function for each side")
        self.limit = witnesses
        self.counts = {}
        self.positions = {}
        self.sample = []

    def add(self, key, position):
        key = _known_key(key)
        n = self.counts.get(key, 0)
        self.counts[key] = n + 1
        if n < self.limit:
            if n == 0:
                self.positions[key] = []
            self.positions[key].append(position)

    def probe(self, key, position, *, index_on_left=False):
        n = self.counts.get(_known_key(key), 0)
        if n and self.limit:
            for other in self.positions[key]:
                self.sample.append((other, position) if index_on_left else (position, other))
                if len(self.sample) == self.limit:
                    self.limit = 0
                    self.positions.clear()
                    break
        return n


def indexed_pairs(left: Iterable, right: Iterable, *, left_key: Callable[[Any], Hashable] = _identity,
                  right_key: Callable[[Any], Hashable] = _identity, witnesses: int = 0) -> PairCount:
    """Count ordered pairs satisfying left_key(x) == right_key(y), including repeats.

    Index right once, then probe each left row once. Witnesses are zero-based
    pairs of positions, in the order of a left-outer, right-inner loop.
    """
    index = _Index(witnesses, left_key, right_key)
    left, right = iter(left), iter(right)
    if left is right:
        raise ValueError("supply independent iterators or a repeatable collection")
    indexed = probed = count = 0
    for y in right:
        index.add(right_key(y), indexed)
        indexed += 1

    for x in left:
        count += index.probe(left_key(x), probed)
        probed += 1
    return PairCount(count, tuple(index.sample), indexed, probed, len(index.counts))


@dataclass(frozen=True)
class ForwardPairCount:
    count: int
    witnesses: tuple[tuple[int, int], ...]
    eligible: int
    rows: int
    distinct_keys: int


def forward_pairs(rows: Iterable, *, left_key: Callable[[Any], Hashable] = _identity,
                  right_key: Callable[[Any], Hashable] = _identity, witnesses: int = 0) -> ForwardPairCount:
    """Count equal keys with the left position strictly before the right.

    Either key may return SKIP to exclude this row from that side. Positions
    are zero-based. Samples are ordered by right position, then left.
    """
    index = _Index(witnesses, left_key, right_key)
    count = eligible = indexed = size = 0
    for pos, row in enumerate(rows):
        # Probe before insertion so a position can never pair with itself.
        right = right_key(row)
        if right is not SKIP:
            eligible += indexed
            count += index.probe(right, pos, index_on_left=True)
        left = left_key(row)
        if left is not SKIP:
            index.add(left, pos)
            indexed += 1
        size += 1
    return ForwardPairCount(count, tuple(index.sample), eligible, size, len(index.counts))


@dataclass(frozen=True)
class Population:
    """Scope identifies the ordered cases, their meaning and the decision."""

    scope: str
    start: int
    stop: int

    def __post_init__(self):
        if not isinstance(self.scope, str) or not self.scope.strip():
            raise ValueError("supply the shared mathematical scope")
        if type(self.start) is not int or type(self.stop) is not int or self.start > self.stop:
            raise ValueError("expected integers start <= stop")

    def _check(self, mask: int):
        if type(mask) is not int or mask < 0 or mask.bit_length() > self.stop - self.start:
            raise ValueError("mask outside the population")

    @property
    def all_cases(self) -> int:
        return (1 << (self.stop - self.start)) - 1

    def indices(self, mask: int) -> Iterator[int]:
        """Enumerate set bits in increasing case order, including nonzero starts."""
        self._check(mask)
        # Clear bits within a byte, avoiding a full-width update per case.
        data = mask.to_bytes((mask.bit_length() + 7) // 8, "little")
        for byte, bits in enumerate(data):
            while bits:
                yield self.start + 8 * byte + (bits & -bits).bit_length() - 1
                bits &= bits - 1

    def scan(self, predicate: Callable[[int], bool | None], *, where: int | None = None) -> Coverage:
        """Evaluate all selected cases, keeping skipped cases undecided."""
        if where is not None:
            self._check(where)
        cases = range(self.start, self.stop) if where is None else self.indices(where)
        size = (self.stop - self.start + 7) // 8
        decided, covered = bytearray(size), bytearray(size)
        for index in cases:
            value = _truth(predicate(index))
            if value is not None:
                byte, shift = divmod(index - self.start, 8)
                decided[byte] |= 1 << shift
                if value:
                    covered[byte] |= 1 << shift
        return Coverage(self, int.from_bytes(decided, "little"), int.from_bytes(covered, "little"))


@dataclass(frozen=True)
class Coverage:
    """True = covered, False = tried and missed, None = unknown or untested."""

    population: Population
    decided: int = field(repr=False)
    covered: int = field(repr=False)

    def __post_init__(self):
        self.population._check(self.decided)
        self.population._check(self.covered)
        if self.covered & ~self.decided:
            raise ValueError("covered cases must be decided")

    @property
    def missed(self) -> int:
        return self.decided ^ self.covered

    @property
    def unknown(self) -> int:
        return self.population.all_cases ^ self.decided

    def _match(self, other: Coverage):
        if self.population != other.population:
            raise ValueError("methods must use the same population and scope")

    def __or__(self, other: Coverage) -> Coverage:
        """A collection covers any success. Only unanimous misses establish a miss."""
        self._match(other)
        covered = self.covered | other.covered
        return Coverage(self.population, covered | (self.decided & other.decided), covered)


@dataclass(frozen=True)
class Comparison:
    population: Population
    overlap: int = field(repr=False)
    old_only: int = field(repr=False)
    new_only: int = field(repr=False)
    survivors: int = field(repr=False)
    unknown: int = field(repr=False)

    def counts(self) -> dict[str, int]:
        return {key: getattr(self, key).bit_count()
                for key in ("overlap", "old_only", "new_only", "survivors", "unknown")}


def compare(baseline: Coverage, proposed: Coverage) -> Comparison:
    """Partition the common universe. Uncertain comparisons earn no gain."""
    baseline._match(proposed)
    return Comparison(
        baseline.population, baseline.covered & proposed.covered,
        baseline.covered & proposed.missed, baseline.missed & proposed.covered,
        baseline.missed & proposed.missed,
        baseline.population.all_cases ^ (baseline.decided & proposed.decided),
    )


@dataclass(frozen=True)
class Countermodels:
    matches: Coverage
    premises: tuple[str, ...]
    reference_conclusion: bool | None
    first: int | None
    # Known changes at the first witness, as (name, reference truth, witness truth).
    differences: tuple[tuple[str, bool, bool], ...]


def _probes(checks):
    if not isinstance(checks, Mapping):
        raise TypeError("supply a mapping of names to predicates")
    pairs = tuple(checks.items())
    for name, check in pairs:
        if not isinstance(name, str) or not name.strip() or not callable(check):
            raise ValueError("each probe needs a name and a predicate")
    return pairs


def countermodels(population: Population, reference: Any, vary: Callable, *,
                  premises: Mapping[str, Callable], conclusion: Callable,
                  distinguish: Mapping[str, Callable] | None = None) -> Countermodels:
    """Search vary(reference, i) for true premises and a false conclusion.

    Use pure functions. Every named premise must hold on the reference. Its
    conclusion may be unknown. Only an explicit failure on a variation with
    all premises established gives a witness to the insufficiency of those
    premises on this family.
    """
    required = _probes(premises)
    probes = _probes({} if distinguish is None else distinguish)
    if not required:
        raise ValueError("name the premises under investigation")
    for name, check in required:
        if _truth(check(reference)) is not True:
            raise ValueError(f"premise {name!r} unestablished on the reference")
    original = _truth(conclusion(reference))
    first = None
    differences = []

    def test(index):
        nonlocal first
        model = vary(reference, index)
        unresolved = False
        for _, check in required:
            value = _truth(check(model))
            if value is False:
                return False
            if value is None:
                unresolved = True
        result = _truth(conclusion(model))
        if result is True:
            return False
        if unresolved or result is None:
            return None
        if first is None:
            first = index
            for name, probe in probes:
                before, after = _truth(probe(reference)), _truth(probe(model))
                if before is not None and after is not None and before != after:
                    differences.append((name, before, after))
        return True

    return Countermodels(population.scan(test), tuple(name for name, _ in required),
                         original, first, tuple(differences))
