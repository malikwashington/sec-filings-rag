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
