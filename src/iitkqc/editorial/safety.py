"""Cheap checks for explicit private identifiers and sign-in solicitations."""

import re

IDENTIFIERS = (
    re.compile(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", re.I),
    re.compile(r"(?<!\w)@[a-z0-9_][a-z0-9_.]{1,29}\b", re.I),
    re.compile(r"\broom\s*(?:no\.?|number|#)?\s*(?:is\s+)?[:=-]?\s*\d{2,}\b", re.I),
    re.compile(r"\broll\s*(?:no\.?|number|id|#)\s*(?:is\s+)?[:=-]?\s*\d{2,}\b", re.I),
    re.compile(
        r"\b(?:guy|girl|student|boy|woman|man|roommate|wingmate|batchmate|ladka|ladki)"
        r"\s+named\s+(?!after\b)[^\W\d_]+\b",
        re.I,
    ),
)
LINK = re.compile(r"https?://\S+|\bwww\.\S+", re.I)
IDENTITY_REQUESTS = (
    re.compile(
        r"\b(?:anyone|someone|somebody|anybody|any1|please|pls|plz)\b[^.!?\n]{0,100}"
        r"\b(?:tell|know|knows|share|reveal|find)\b[^.!?\n]{0,60}"
        r"\b(?:his|her|their|your)\s+(?:full\s+)?name\b",
        re.I,
    ),
    re.compile(
        r"\b(?:koi|please|pls|plz)\b[^.!?\n]{0,80}\b(?:uska|uski|unka)\s+naam\b"
        r"[^.!?\n]{0,30}\b(?:bata\w*|bta\w*)\b",
        re.I,
    ),
)
SIGN_IN_REQUEST = re.compile(
    r"\b(?:just\s+(?:sign\s*(?:in|up)|log\s*in)|"
    r"(?:sign\s*(?:in|up)|log\s*in|register)\s+(?:with|using)\s+your|"
    r"enter\s+your\s+(?:email|mail|password|otp)|check\s+spam\s+for\s+otp)\b",
    re.I,
)


def safety_issue(text: str) -> str:
    if any(pattern.search(text) for pattern in IDENTIFIERS):
        return "identifying_details"
    if any(pattern.search(text) for pattern in IDENTITY_REQUESTS):
        return "identity_seeking"
    if LINK.search(text) and SIGN_IN_REQUEST.search(text):
        return "external_sign_in"
    return ""
