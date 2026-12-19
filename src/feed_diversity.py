"""Local editorial preferences over validated, positive scores in base rank order."""

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from content_taxonomy import normalize_category
from model import Confession, ConfessionScore

IST = ZoneInfo("Asia/Kolkata")
# Index zero is handled separately as the immediate-repeat rule.
REPEAT_PENALTIES = (0, 2.5, 1.25)
HISTORY_SIZE = len(REPEAT_PENALTIES)
STRONG_SCORE = 75
MAX_GAP = 5
SLOT_BONUS = 1.25
LUNCH_TOPICS = {
    "hall_politics",
    "mess_disaster",
    "exam_endsem_panic",
    "prof_moment",
    "lab_assignment_suffering",
}
EVENING_TOPICS = {"secret_crush", "wing_nostalgia", "convocation_feels"}


@dataclass(frozen=True)
class RankedPost:
    post: Confession
    score: ConfessionScore

    @property
    def topic(self) -> str:
        return normalize_category(self.post.category)


def time_slot(now: datetime) -> str:
    hour = now.astimezone(IST).hour
    if 9 <= hour < 12:
        return "morning"
    if 12 <= hour < 16:
        return "lunch"
    if 16 <= hour < 21:
        return "evening"
    return "off"


def matches_slot(candidate: RankedPost, slot: str) -> bool:
    angle = candidate.post.angle
    score = candidate.score
    if slot == "morning":
        return angle == "humour" or (score.relatability >= 3 and score.iitk_specificity >= 2)
    if slot == "lunch":
        return angle == "discussion" or candidate.topic in LUNCH_TOPICS
    if slot == "evening":
        return (
            angle == "heartfelt"
            or candidate.topic in EVENING_TOPICS
            or score.storytelling == 4
            or score.emotional_impact == 4
        )
    return False


def close_contenders(ranked: list[RankedPost]) -> list[RankedPost]:
    """Weak batches allow exact ties only. Never chain gaps between runners-up."""
    best = ranked[0].score.weighted_score
    cutoff = max(STRONG_SCORE, best - MAX_GAP) if best >= STRONG_SCORE else best
    return [item for item in ranked if item.score.weighted_score >= cutoff]


def choose_next(ranked: list[RankedPost], recent: list[str], slot: str) -> RankedPost:
    """Choose one post. The caller updates newest-first history only on success."""
    history = recent[:HISTORY_SIZE]

    def preference(candidate: RankedPost) -> tuple[bool, float, float, bool]:
        topic = candidate.topic
        age = history.index(topic) if topic in history else None
        penalty = REPEAT_PENALTIES[age] if age is not None else 0
        match = matches_slot(candidate, slot)
        adjusted = candidate.score.weighted_score - penalty + (SLOT_BONUS if match else 0)
        return (age != 0, adjusted, -penalty, match)

    # max keeps the first item on ties, preserving total, sendability and input order.
    return max(close_contenders(ranked), key=preference)
