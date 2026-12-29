"""Compare finite coverage and test implications on user-defined variations.

Bit i records case start + i. Predicates return exactly True, False or None
(undecided). See finite.md for the mathematical contract.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any


def _truth(value):
    if value is not True and value is not False and value is not None:
        raise TypeError("return True, False or None explicitly")
    return value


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
