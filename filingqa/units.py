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

    def is_usd(self) -> bool:
        return (
            not self.conflict
            and not self.denominator
            and self.numerator == (Measure("http://www.xbrl.org/2003/iso4217", "USD"),)
        )
