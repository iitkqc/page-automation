"""Compare submissions without sending publication history to a model."""

import hashlib
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache


@lru_cache(maxsize=8192)
def normalized_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(char for char in text if char not in "\u200b\u200c\u200d\ufeff")
    text = re.sub(r"(?<=\w)['\u2018\u2019\u02bc](?=\w)", "", text)
    text = "".join(" " if unicodedata.category(char).startswith("P") else char for char in text)
    return " ".join(text.split())


def content_key(text: str) -> str:
    normalized = normalized_text(text)
    return hashlib.sha256(normalized.encode()).hexdigest() if normalized else ""


def near_duplicate(text: str, previous: str) -> bool:
    """Flag almost identical long copies for review, never merely a shared topic."""
    left = " ".join(re.findall(r"\w+", normalized_text(text)))
    right = " ".join(re.findall(r"\w+", normalized_text(previous)))
    if min(len(left), len(right)) < 100 or not right:
        return False
    if min(len(left), len(right)) / max(len(left), len(right)) < 0.95:
        return False
    a, b = set(left.split()), set(right.split())
    if len(a & b) / len(a | b) < 0.9:
        return False
    return SequenceMatcher(None, left, right, autojunk=False).ratio() >= 0.97
