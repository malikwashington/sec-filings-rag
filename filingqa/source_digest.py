import re


_SCRIPT_TAG = re.compile(
    rb'<script type="text/javascript"  src="/[A-Za-z0-9/_-]{1,512}"></script>'
    rb'(?=[ \t\n\r\f]*</[Bb][Oo][Dd][Yy]>)'
)


def canonical(data: bytes) -> tuple[bytes, bool]:
    last_match = None
    for match in _SCRIPT_TAG.finditer(data):
        last_match = match
    if last_match is None:
        return data, False

    start, end = last_match.span()
    return data[:start] + data[end:], True
