from dataclasses import dataclass


@dataclass(frozen=True)
class Measure:
    namespace: str
    local: str


@dataclass(frozen=True)
class Unit:
    numerator: tuple[Measure, ...]
    denominator: tuple[Measure, ...]
    conflict: bool
