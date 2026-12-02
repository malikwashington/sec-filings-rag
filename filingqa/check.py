import re
from decimal import Decimal
from itertools import groupby

from filingqa import calc


def validate_reply(reply: object) -> bool:
    if not isinstance(reply, dict) or reply.keys() != {"sections", "not_found"}:
        return False

    sections = reply["sections"]
    not_found = reply["not_found"]
    if not isinstance(sections, list) or not isinstance(not_found, list):
        return False

    for section in sections:
        if not isinstance(section, dict) or section.keys() != {"kind", "blocks"}:
            return False
        if section["kind"] not in ("summary", "figures", "discussion", "comparison"):
            return False
        blocks = section["blocks"]
        if not isinstance(blocks, list):
            return False

        for block in blocks:
            if not isinstance(block, dict) or block.keys() != {"type", "parts"}:
                return False
            parts = block["parts"]
            if block["type"] != "claim" or not isinstance(parts, list) or not parts:
                return False

            for part in parts:
                if not isinstance(part, dict):
                    return False
                keys = part.keys()
                if keys == {"text"}:
                    if not isinstance(part["text"], str) or not part["text"]:
                        return False
                    continue
                if keys != {"ref"} and keys != {"ref", "start", "end"}:
                    return False
                ref = part["ref"]
                if not isinstance(ref, str) or not ref:
                    return False
                if "start" in part and (
                    not ref.startswith("S-")
                    or type(part["start"]) is not int
                    or type(part["end"]) is not int
                ):
                    return False

    for entry in not_found:
        if not isinstance(entry, dict) or entry.keys() != {"reason", "subject"}:
            return False
        if entry["reason"] not in (
            "no evidence served",
            "company not in corpus",
            "period not covered",
            "metric not available",
        ):
            return False
        subject = entry["subject"]
        if not isinstance(subject, str) or not re.fullmatch(
            r"[A-Z][A-Z0-9.-]{0,9}|[0-9]{10}-[0-9]{2}-[0-9]{6}", subject
        ):
            return False

    return True


_CALC_FIELDS = {
    "kind", "handle", "ticker", "metric", "span", "period_start", "period_end",
    "unit", "value", "rule", "version", "places", "accession", "filed", "inputs",
}
# Calculations with more than one route (EBITDA) name the route they took.
_CALC_LABEL_FIELDS = {"basis", "label"}
_DECIMAL_VALUE = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def _calculation_matches(handle: str, item: dict) -> bool:
    try:
        if not isinstance(item, dict) or item.keys() - _CALC_LABEL_FIELDS != _CALC_FIELDS:
            return False
        if item["kind"] != "evidence" or item["handle"] != handle:
            return False
        value = item["value"]
        if not isinstance(value, str) or not _DECIMAL_VALUE.fullmatch(value):
            return False
        recomputed = calc.recompute(item)
        return (
            recomputed is not None
            and Decimal(value) == Decimal(recomputed)
            and calc.calc_id(item) == handle
        )
    except Exception:
        return False


def _reference_reason(claim: dict, evidence: dict[str, dict]) -> str | None:
    references = [part for part in claim["parts"] if "ref" in part]
    if not references:
        return "no_reference"
    if any(part["ref"] not in evidence for part in references):
        return "unknown_reference"

    for part in references:
        if "start" not in part:
            continue
        interval = re.search(r"@([0-9]+)-([0-9]+)\Z", part["ref"])
        if interval is None:
            return "interval_outside_served"
        served_start, served_end = map(int, interval.groups())
        if not served_start <= part["start"] < part["end"] <= served_end:
            return "interval_outside_served"

    for part in references:
        handle = part["ref"]
        if handle.startswith("C-") and not _calculation_matches(handle, evidence[handle]):
            return "calculation_mismatch"

    return None


_NUMBER_WORD = (
    r"(?!one-(?:time|offs?)\b)(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|million|billion|trillion|half|double|triple|percent)"
)
_UNSIGNED_FIGURE = r"[$£€¥]?(?:[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?|\.[0-9]+)"
_LITERAL_NUMBER = re.compile(
    rf"(?:(?P<figure>[-+]?{_UNSIGNED_FIGURE})|"
    rf"(?P<word>\b{_NUMBER_WORD}(?:-{_NUMBER_WORD})*\b))"
    r"(?P<suffix>(?:\s+(?:hundred|thousand|million|billion|trillion)\b)*"
    r"(?:\s*%|\s+(?:percent|dollars?|euros?|pounds?|yen|shares?|basis\s+points?)\b)?)"
    rf"(?:-(?={_UNSIGNED_FIGURE}))?",
    re.IGNORECASE,
)


_COMPANY_COUNT_WORDS = "two three four five six seven eight nine ten eleven twelve".split()


def _literal_numbers(claim: dict, company_count: int | None) -> list[str]:
    count_phrase = None
    if company_count is not None and 2 <= company_count <= 12:
        word = _COMPANY_COUNT_WORDS[company_count - 2]
        count_phrase = re.compile(
            rf"\b(?:all|the|these|those|each\s+of\s+the)\s+{word}\b", re.IGNORECASE
        )

    matched = []
    for part in claim["parts"]:
        if "text" not in part:
            continue
        text = part["text"]
        if count_phrase is not None:
            text = count_phrase.sub(" ", text)
        for match in _LITERAL_NUMBER.finditer(text):
            figure, word, suffix = match.groups()
            matched.append((figure if figure is not None else word.lower()) + suffix)
    return matched


def _literal_quote(claim: dict) -> str | None:
    for part in claim["parts"]:
        if "text" not in part:
            continue
        text = part["text"]
        for index, character in enumerate(text):
            if character in '"“”‘':
                return character
            if character not in "'’":
                continue
            between_letters = (
                0 < index < len(text) - 1
                and text[index - 1].isalpha()
                and text[index + 1].isalpha()
            )
            plural_possessive = (
                2 <= index < len(text) - 2
                and text[index - 2].isalpha()
                and text[index - 1] == "s"
                and text[index + 1] == " "
                and text[index + 2].isalpha()
            )
            if not (between_letters or plural_possessive):
                return character
    return None


def _levenshtein(word: str, expected: str) -> int:
    previous = list(range(len(expected) + 1))
    for index, letter in enumerate(word, 1):
        current = [index]
        for column, target in enumerate(expected, 1):
            current.append(min(
                previous[column] + 1,
                current[column - 1] + 1,
                previous[column - 1] + (letter != target),
            ))
        previous = current
    return previous[-1]


def _spelling_findings(
    claim: dict, candidates: list[tuple[str, str]], known: set[str]
) -> list[dict]:
    findings = []
    seen = set()
    for part in claim["parts"]:
        for is_letter, letters in groupby(part.get("text", ""), str.isalpha):
            if not is_letter:
                continue
            word = "".join(letters)
            normalized = word.casefold()
            if len(word) < 6 or normalized in known or normalized in seen:
                continue
            seen.add(normalized)
            match = min(
                (
                    (_levenshtein(normalized, expected), ticker, expected)
                    for ticker, expected in candidates
                    if abs(len(normalized) - len(expected)) <= 2
                ),
                default=None,
            )
            if match is not None and 0 < match[0] <= 2:
                _, ticker, expected = match
                findings.append({
                    "kind": "name_spelling", "word": word,
                    "expected": expected, "ticker": ticker,
                })
    return findings


def check(reply: object, evidence: dict[str, dict], spelling=None, *, company_count=None) -> dict:
    sections = []
    rejected = []
    if not validate_reply(reply):
        return {
            "schema_ok": False,
            "sections": sections,
            "rejected": rejected,
            "not_found": [],
            "outcome": None,
        }

    candidates = []
    known = set()
    if spelling is not None:
        known = {word.casefold() for word in spelling["known"]}
        candidates = [
            (ticker, word.casefold())
            for ticker, words in spelling["scope"].items()
            for word in words
            if len(word) >= 6
        ]

    for section_index, section in enumerate(reply["sections"]):
        kept = []
        for block_index, claim in enumerate(section["blocks"]):
            reason = _reference_reason(claim, evidence)
            details = {}
            if reason is None:
                if matched := _literal_numbers(claim, company_count):
                    reason = "literal_number"
                    details = {"matched": matched}
                elif quote := _literal_quote(claim):
                    reason = "literal_quote"
                    details = {"quote": quote}

            if reason is None:
                if candidates:
                    findings = _spelling_findings(claim, candidates, known)
                    if findings:
                        claim = {**claim, "findings": findings}
                kept.append(claim)
            else:
                rejected.append({
                    "section": section_index,
                    "block": block_index,
                    "reason": reason,
                    "parts": claim["parts"],
                    **details,
                })

        if kept:
            sections.append({"kind": section["kind"], "blocks": kept})

    not_found = reply["not_found"]
    if not sections:
        outcome = "not_found"
    elif rejected or not_found:
        outcome = "partial"
    else:
        outcome = "answered"

    return {
        "schema_ok": True,
        "sections": sections,
        "rejected": rejected,
        "not_found": not_found,
        "outcome": outcome,
    }
