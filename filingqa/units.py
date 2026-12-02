from dataclasses import dataclass, field
from html.parser import HTMLParser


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


_INSTANCE = "http://www.xbrl.org/2003/instance"
_INLINE = {
    "http://www.xbrl.org/2008/inlineXBRL",
    "http://www.xbrl.org/2013/inlineXBRL",
}
_VOID = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)


def _expand(name: str, namespaces: dict[str, str]) -> tuple[str, str]:
    prefix, separator, local = name.partition(":")
    if not separator:
        return namespaces.get("", ""), prefix
    return namespaces.get(prefix.lower(), ""), local


@dataclass
class _Element:
    tag: str
    namespaces: dict[str, str]
    in_header: bool
    unit_id: str | None
    measures: list[Measure] = field(default_factory=list)
    measure_text: list[str] | None = None
    denominator: list[Measure] = field(default_factory=list)
    divided: bool = False
    divide_owner: "_Element | None" = None
    is_divide_side: bool = False


class _UnitParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[_Element] = []
        self.units: dict[str, Unit] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID:
            return
        parent = self.elements[-1] if self.elements else None
        namespaces = parent.namespaces.copy() if parent else {}
        for name, value in attrs:
            if name == "xmlns" or name.startswith("xmlns:"):
                namespaces[name[6:]] = value or ""
        namespace, local = _expand(tag, namespaces)
        # Some inline filings omit the declaration for the conventional ix prefix.
        header = local == "header" and (
            namespace in _INLINE or (tag == "ix:header" and "ix" not in namespaces)
        )
        in_header = header or (parent is not None and parent.in_header)
        unit_id = None
        if in_header and (namespace, local) == (_INSTANCE, "unit"):
            unit_id = dict(attrs).get("id")
        element = _Element(tag, namespaces, in_header, unit_id)
        if parent and namespace == _INSTANCE:
            if local == "divide" and parent.unit_id:
                parent.divided = True
                parent.measures.clear()
                element.divide_owner = parent
            elif parent.divide_owner and local in {"unitnumerator", "unitdenominator"}:
                element.is_divide_side = True
                owner = parent.divide_owner
                element.measures = owner.measures if local == "unitnumerator" else owner.denominator
            elif local == "measure" and (
                parent.is_divide_side or (parent.unit_id and not parent.divided)
            ):
                element.measure_text = []
        self.elements.append(element)

    def handle_data(self, data: str) -> None:
        if self.elements and self.elements[-1].measure_text is not None:
            self.elements[-1].measure_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.elements) - 1, -1, -1):
            element = self.elements[index]
            if element.tag == tag:
                del self.elements[index:]
                break
        else:
            return
        if element.measure_text is not None:
            name = "".join(element.measure_text).strip()
            if name:
                namespace, local = _expand(name, element.namespaces)
                self.elements[-1].measures.append(Measure(namespace, local))
        if element.unit_id and (element.measures or element.divided):
            numerator = tuple(sorted(
                element.measures, key=lambda measure: (measure.namespace, measure.local)
            ))
            denominator = tuple(sorted(
                element.denominator, key=lambda measure: (measure.namespace, measure.local)
            ))
            first = self.units.get(element.unit_id)
            if first is None:
                self.units[element.unit_id] = Unit(numerator, denominator, False)
            elif not first.conflict and (first.numerator, first.denominator) != (numerator, denominator):
                self.units[element.unit_id] = Unit(first.numerator, first.denominator, True)


def read_units(page: bytes) -> dict[str, Unit]:
    """Unit id -> unit, from the unit declarations in one SEC page."""
    parser = _UnitParser()
    parser.feed(page.decode("utf-8", errors="replace"))
    parser.close()
    return parser.units
