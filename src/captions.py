"""Optional Instagram copy for IITK Quick Confessions."""

import re
import unicodedata

MAX_WORDS = 14
MAX_CHARS = 100

CAPTION_GUIDE = f"""
Write the caption last, only for an approved confession. Default to "".
The post already shows the student's words. If the ending lands on its own,
the writer is vulnerable, or your line would fit an unrelated post, leave it blank.

Otherwise give one short observation a wingie might make after reading it.
Pick a concrete detail or contrast from this story. Add a gentle, funny or
recognizable angle without summarizing, quoting or spoiling the ending.
Match the writer's English, Hindi or Hinglish. Never invent a detail, identity,
relationship or motive. No admin voice, labels, hashtags, handles, links, advice,
generic praise, engagement requests or jokes at a student's expense.
One line, at most {MAX_WORDS} words and {MAX_CHARS} characters.

Use these examples to decide when to add a line. Write fresh wording each time.
- A wingmate hears all the news before anyone tells them → "Every wing has its own news desk."
- A cycle turns up outside a different lecture hall → "Cycle ki bhi class thi kya?"
- On my last night in the hall, I left my door open until everyone came home. → ""
""".strip()

_UNWANTED = re.compile(
    r"[#@]|https?://|www\.|\b[\w-]+\.[a-z]{2,}\b|(?:\d[\s().-]*){10}"
    r"|^\W*(?:(?:ai\s+|qc\s+)?admin\b|(?:caption|reply|response)\s*[:\-–—])"
    r"|\b(?:tag (?:your|a|that|someone)|comment below|share this|send this to|like if)\b",
    re.IGNORECASE,
)


def caption_key(text: str) -> str:
    """Ignore punctuation and emoji while keeping the combining marks in Hindi."""
    text = unicodedata.normalize("NFKC", text).casefold().replace("\ufe0f", "")
    words = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text)
    return " ".join(words.split())


def clean_caption(value: str | None, *, source: str = "") -> str:
    """Discard unsuitable copy intact. Never truncate it or fall back to the submission."""
    if not value:
        return ""
    line = unicodedata.normalize("NFKC", value).strip()
    if len(line.splitlines()) != 1:
        return ""
    words = line.split()
    line = " ".join(words)
    if len(words) > MAX_WORDS or len(line) > MAX_CHARS or _UNWANTED.search(line):
        return ""
    key = caption_key(line)
    if not any(c.isalpha() for c in key) or key in {
        "none",
        "null",
        "n a",
        "no caption",
        "no caption needed",
        "so relatable",
        "so true",
    }:
        return ""
    if source and f" {key} " in f" {caption_key(source)} ":
        return ""
    return line
