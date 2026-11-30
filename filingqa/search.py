def cut_passages(text: str, max_chars: int = 1500) -> list[tuple[int, int]]:
    if text and max_chars < 1:
        raise ValueError("max_chars must be positive")

    passages = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            first_end = end - max_chars // 5
            for candidate in range(end, first_end - 1, -1):
                if text[candidate - 1] in ".?!" and text[candidate].isspace():
                    end = candidate
                    break
        passages.append((start, end))
        start = end
    return passages
