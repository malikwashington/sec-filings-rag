import re

from .search import query_words


_SYNONYMS = {"revenue": ("revenues", "sales", "turnover", "top line")}
_QUARTER = re.compile(r"\b(?:quarter|quarterly|q[1-4])\b")
_STOP_WORDS = frozenset(
    "a an and are as at be been by did do does for from had has have how in is it "
    "its of on or that the their this to was were what when where which who why "
    "will with would you".split()
)


def _every_word_query(question, tickers):
    excluded = _STOP_WORDS | {ticker.lower() for ticker in tickers}
    words = [word for word in query_words(question) if word not in excluded]
    longest = sorted(range(len(words)), key=lambda index: len(words[index]), reverse=True)[:3]
    return " ".join(words[index] for index in sorted(longest))


def plan(question, tickers, metrics, max_calls=8, all_words=False) -> list[dict]:
    if not tickers or max_calls < 1:
        return []

    folded = question.casefold()
    span = "quarter" if _QUARTER.search(folded) else "year"
    calls = []
    for metric in metrics:
        name = metric.replace("_", " ").casefold()
        names = (name, *_SYNONYMS.get(name, ()))
        if any(re.search(rf"\b{re.escape(word)}\b", folded) for word in names):
            calls.extend(
                {"tool": "get_facts", "arguments": {"tickers": [ticker], "metric": metric, "span": span}}
                for ticker in tickers
            )

    query = _every_word_query(question, tickers) if all_words else question[:200]
    if query or not all_words:
        calls.append({
            "tool": "search_text",
            "arguments": {"query": query, "tickers": list(tickers[:20]), "k": 8},
        })
    return calls[:max_calls]
