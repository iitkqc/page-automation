"""Local queue priority and editorial preferences over validated scores."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from iitkqc.editorial.topics import normalize_category
from iitkqc.models import Confession, ConfessionScore

IST = ZoneInfo("Asia/Kolkata")
REPEAT_PENALTIES = (0, 2.5, 1.25)
HISTORY_SIZE = len(REPEAT_PENALTIES)
REVIEW_FLOOR = 50
QUALITY_FLOOR = 65
STRONG_SCORE = 75
EXCEPTIONAL_SCORE = 85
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
    age_bonus: int = 0

    @property
    def priority_score(self) -> float:
        return self.score.weighted_score + self.age_bonus

    @property
    def topic(self) -> str:
        return normalize_category(self.post.category)


def _age_bonus(age: timedelta) -> int:
    if age >= timedelta(hours=24):
        return 10
    if age >= timedelta(hours=12):
        return 6
    if age >= timedelta(hours=6):
        return 3
    return 0


def prioritize(
    ranked: list[RankedPost], submitted_at: dict[int, datetime], now: datetime
) -> list[RankedPost]:
    """Recompute queue priority without changing the quality ratings."""
    ages = {}
    candidates = []
    for item in ranked:
        row = item.post.row_num
        submitted = submitted_at.get(row)
        age = timedelta()
        if (
            submitted is not None
            and submitted.utcoffset() is not None
            and now.utcoffset() is not None
        ):
            age = now.astimezone(UTC) - submitted.astimezone(UTC)
        ages[row] = age
        candidates.append(replace(item, age_bonus=_age_bonus(age)))
    return sorted(
        candidates,
        key=lambda item: (
            item.priority_score,
            item.score.weighted_score,
            item.score.sendability,
            ages[item.post.row_num],
        ),
        reverse=True,
    )


def regular_limit(size: int, ranked: list[RankedPost]) -> int:
    """Cap regular attempts by distinct batch size and eligible raw scores."""
    if size <= 0 or not ranked:
        return 0
    if size == 3 and sum(item.score.weighted_score >= EXCEPTIONAL_SCORE for item in ranked) >= 2:
        return 2
    return min(len(ranked), 2 if size >= 4 else 1)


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
        return angle in {"discussion", "debate"} or candidate.topic in LUNCH_TOPICS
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
    leader = ranked[0]
    if leader.score.weighted_score < STRONG_SCORE:
        return [item for item in ranked if item.priority_score == leader.priority_score]
    cutoff = leader.priority_score - MAX_GAP
    return [
        item
        for item in ranked
        if item.score.weighted_score >= STRONG_SCORE and item.priority_score >= cutoff
    ]


def choose_next(ranked: list[RankedPost], recent: list[str], slot: str) -> RankedPost:
    """Choose one post. The caller updates newest-first history only on success."""
    history = recent[:HISTORY_SIZE]

    def preference(candidate: RankedPost) -> tuple[bool, bool, float, float, bool]:
        topic = candidate.topic
        age = history.index(topic) if topic in history else None
        penalty = REPEAT_PENALTIES[age] if age is not None else 0
        match = matches_slot(candidate, slot)
        adjusted = candidate.priority_score - penalty + (SLOT_BONUS if match else 0)
        debate = (
            candidate.post.angle == "debate"
            and candidate.score.sendability >= 3
            and candidate.score.weighted_score >= QUALITY_FLOOR
        )
        return (age != 0, debate, adjusted, -penalty, match)

    return max(close_contenders(ranked), key=preference)
