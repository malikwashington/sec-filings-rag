import re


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

    return None


_LITERAL_NUMBER = re.compile(
    r"[0-9]|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|million|billion|trillion|half|double|triple|percent)\b",
    re.IGNORECASE,
)


def _has_literal_number(claim: dict) -> bool:
    return any(
        _LITERAL_NUMBER.search(part["text"]) is not None
        for part in claim["parts"]
        if "text" in part
    )


def _has_literal_quote(claim: dict) -> bool:
    for part in claim["parts"]:
        if "text" not in part:
            continue
        text = part["text"]
        for index, character in enumerate(text):
            if character in '"“”‘':
                return True
            if character in "'’" and not (
                0 < index < len(text) - 1
                and text[index - 1].isalpha()
                and text[index + 1].isalpha()
            ):
                return True
    return False
