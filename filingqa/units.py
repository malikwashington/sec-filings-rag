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

    def label(self) -> str:
        numerator = "*".join(measure.local for measure in self.numerator)
        if self.denominator:
            denominator = "*".join(measure.local for measure in self.denominator)
            return f"{numerator}/{denominator}"
        return numerator
