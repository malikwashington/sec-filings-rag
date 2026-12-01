import re


_NOTE_REFERENCE = re.compile(r"\(\s*(?:note\s+\d+[a-z]?|\d+|[a-z])\s*\)")
_FOOTNOTE_DIGITS = re.compile(r"(?<=[^\W\d_])\d+\b")
_GENERIC_WORDS = frozenset(
    "total totals consolidated company companies worldwide combined reported gaap as the "
    "and of for at in amount amounts balance balances end ending period year quarter "
    "unaudited january february march april may june july august september october "
    "november december".split()
)


def normalise(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = _NOTE_REFERENCE.sub("", text)
    text = _FOOTNOTE_DIGITS.sub("", text)
    text = "".join(char if char.isalpha() or char in "&'" else " " for char in text)
    return " ".join(text.split())


def is_generic(normalised: str) -> bool:
    return all(word in _GENERIC_WORDS for word in normalised.split())


def passes(label_rule: dict, normalised: str) -> bool:
    return (
        bool(normalised)
        and any(re.search(pattern, normalised) for pattern in label_rule["accept"])
        and not any(re.search(pattern, normalised) for pattern in label_rule["reject"])
    )
