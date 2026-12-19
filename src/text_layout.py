"""Find natural breaks without rewriting the author's words or whitespace."""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Callable, Iterator

_BOUNDARY = re.compile(r"""([.!?…।॥。！？]+)["'’”»›)\]}]*\s*|\s+""")
_ABBREVIATION = re.compile(
    r"\b(?:(?i:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|b\.tech|m\.tech|ph\.d)"
    r"|[A-HJ-Z]|(?:[a-zA-Z]\.)+[a-zA-Z])\.$"
)


def _sentence_ends(text: str) -> Iterator[int]:
    first = len(text) - len(text.lstrip())
    if first == len(text):
        return
    for match in _BOUNDARY.finditer(text, first):
        if match.end() == len(text):
            break
        if any(c in match[0] for c in "\r\n\u2028\u2029"):
            yield match.end()
        elif not match[1]:
            continue
        elif not match[0][-1].isspace():
            # Adjacent Hindi sentences need no gap. Avoid decimals and URLs.
            if match[1][-1] in "।॥。！？" and text[match.end()].isalnum():
                yield match.end()
        elif match[1] == ".":
            # Inspect only a short suffix, including for a long run of initials.
            pos = match.start()
            if _ABBREVIATION.search(text, max(0, pos - 24), pos + 1):
                continue
            if text[max(0, pos - 2) : pos].lower() == "no" and text[match.end()].isdigit():
                continue
            yield match.end()
        else:
            yield match.end()
    yield len(text)


def sentence_spans(text: str) -> list[str]:
    """Return source slices, keeping each sentence's trailing whitespace."""
    spans = []
    start = 0
    for end in _sentence_ends(text):
        part = text[start:end]
        # A trailing reaction like "💀" belongs with the line that earned it.
        if spans and not any(ch.isalnum() for ch in part):
            spans[-1] += part
        else:
            spans.append(part)
        start = end
    return spans


def graphemes(text: str) -> Iterator[str]:
    """Keep common combining sequences, Indic conjuncts and emoji together."""
    start = 0
    for i in range(1, len(text)):
        prev, char = text[i - 1], text[i]
        if (
            unicodedata.category(char).startswith("M")
            or char in "\u200c\u200d"
            or prev == "\u200d"
            or (unicodedata.combining(prev) == 9 and char.isalpha())  # virama
            or "\U0001f3fb" <= char <= "\U0001f3ff"
            or "\U000e0020" <= char <= "\U000e007f"
            or ("🇦" <= prev <= "🇿" and "🇦" <= char <= "🇿" and i - start == 1)
            or (prev == "\r" and char == "\n")
        ):
            continue
        yield text[start:i]
        start = i
    if text:
        yield text[start:]


def _fitting_end(first: int, limit: int, fits: Callable[[int], bool]) -> int:
    # Bound each probe even if the caller allows a whole book on one page.
    step = 512
    low = first
    while low < limit:
        high = min(limit, first + step)
        if not fits(high):
            while high - low > 1:
                mid = (low + high) // 2
                if fits(mid):
                    low = mid
                else:
                    high = mid
            break
        low = high
        step *= 2
    if low == first:
        raise ValueError("A single grapheme cannot fit on the page")
    return low


def paginate(text: str, max_chars: int, fits: Callable[[str], bool]) -> list[str]:
    """Prefer sentences, then words, then graphemes. Blank input has no pages.

    The character budget excludes margin whitespace. The renderer's fit test
    receives exact source slices and should be monotone as text is appended.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")

    sentences = list(_sentence_ends(text))
    words = []
    visible = [0]
    raw = [0]
    for token in re.finditer(r"(\S+)\s*", text):
        pos = token.start()
        for cluster in graphemes(token[1]):
            pos += len(cluster)
            visible.append(pos)
            raw.append(pos)
        # Keep even very large gaps on an adjacent page, never on their own.
        raw[-1] = token.end()
        words.append(token.end())

    pages = []
    first = 0
    start = 0
    content_start = len(text) - len(text.lstrip())
    while first < len(raw) - 1:
        limit = bisect_right(visible, content_start + max_chars, first) - 1
        last = _fitting_end(first, limit, lambda i, start=start: fits(text[start : raw[i]]))
        end = raw[last]
        for boundaries in (sentences, words):
            index = bisect_right(boundaries, end) - 1
            if (
                index >= 0
                and (cut := boundaries[index]) > start
                and (cut == end or fits(text[start:cut]))
            ):
                end = cut
                break
        pages.append(text[start:end])
        start = content_start = end
        first = bisect_right(raw, end, first) - 1
    return pages
