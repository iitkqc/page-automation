"""Canonical labels shared by the prompt, feed selector and history stores."""

import re

DEFAULT_CATEGORY = "campus_life"

_KEYWORDS = {
    "hall_politics": ("hall", "hostel", "wing politics"),
    "mess_disaster": ("mess", "canteen"),
    "placement_meltdown": ("placement",),
    "exam_endsem_panic": ("exam", "endsem", "midsem"),
    "prof_moment": ("prof", "faculty"),
    "lab_assignment_suffering": ("lab", "assignment", "submission"),
    "secret_crush": ("crush", "romance", "love"),
    "wing_nostalgia": ("wing", "nostalgia"),
    "fest_energy": ("fest", "antaragni", "udghosh"),
    "cdc_intern_chaos": ("cdc", "intern"),
    "convocation_feels": ("convocation", "farewell", "graduation"),
    "campus_lore": ("legend", "lore"),
}

IITK_CONTENT_CATEGORIES = (*_KEYWORDS, DEFAULT_CATEGORY)


def normalize_category(category: str | None) -> str:
    """Keep the first matching topic when the model returns a mixed label."""
    label = re.sub(r"[^a-z0-9]+", " ", (category or "").lower()).strip()
    if label == "hostel nostalgia":
        return "wing_nostalgia"
    for topic, keywords in _KEYWORDS.items():
        if any(word in label for word in keywords):
            return topic
    return DEFAULT_CATEGORY
