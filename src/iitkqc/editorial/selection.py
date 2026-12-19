"""Evaluate the oldest open window and retain eligible runners-up between runs."""

from dataclasses import dataclass
from datetime import datetime

from iitkqc.editorial.diversity import (
    EXCEPTIONAL_SCORE,
    QUALITY_FLOOR,
    REVIEW_FLOOR,
    RankedPost,
    prioritize,
    regular_limit,
)
from iitkqc.editorial.review import MIN_REGULAR_LENGTH, moderate
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.integrations.queue_tab import QueueEntry
from iitkqc.models import Confession, ConfessionScore

WINDOW_SIZE = 5


@dataclass
class Selection:
    candidates: list[Confession]
    ranked: list[RankedPost]
    skipped: list[int]
    limit: int


def select_regular(
    regular: list[Confession],
    entries: dict[int, QueueEntry],
    reviewer: NvidiaReviewer,
    seen: set[str],
    now: datetime,
) -> Selection:
    """Input follows the sheet reader's newest-first order. Holds take no slots."""
    scores: dict[int, ConfessionScore] = {}
    candidates = []
    for post in reversed(regular):
        entry = entries[post.row_num]
        if entry.token:
            score = reviewer.cache.restore(post, entry.token)
            if score is not None:
                if entry.state == "review" and score.weighted_score >= REVIEW_FLOOR:
                    continue
                scores[post.row_num] = score
            else:
                entry.token = ""
                entry.attempts = 0
        candidates.append(post)
        if len(candidates) == WINDOW_SIZE:
            break
    candidates.reverse()

    fresh = []
    size = 0
    for post in candidates:
        number = post.row_num
        key = " ".join(post.text.casefold().split())
        if not key or key in seen or len(post.text) < MIN_REGULAR_LENGTH:
            scores.pop(number, None)
            continue
        seen.add(key)
        size += 1
        if number not in scores:
            fresh.append(post)

    approved = moderate(reviewer, fresh, set())
    for score in reviewer.rank_confessions(approved):
        post = approved[score.id - 1]
        scores[post.row_num] = score
        entries[post.row_num].token = reviewer.cache.encode(post, score)

    ranked = []
    skipped = []
    submitted = {}
    for index, post in enumerate(candidates, 1):
        number = post.row_num
        entry = entries[number]
        score = scores.get(number)
        if post in fresh:
            entry.evaluated_at = now.isoformat(timespec="seconds")
        entry.score = score.weighted_score if score else None
        entry.category = post.category or "" if score else ""
        if not score or score.weighted_score < REVIEW_FLOOR:
            skipped.append(number)
            entry.token = ""
            entry.state = "pending"
        elif score.weighted_score < QUALITY_FLOOR:
            entry.state = "review"
        else:
            entry.state = "ready"
            ranked.append(RankedPost(post, score.model_copy(update={"id": index})))
            if entry.submitted_at:
                submitted[number] = datetime.fromisoformat(entry.submitted_at)

    limit = regular_limit(size, ranked)
    if size == 3 and limit == 2:
        ranked = [item for item in ranked if item.score.weighted_score >= EXCEPTIONAL_SCORE]
    print(f"Regular window={len(candidates)} new reviews={len(fresh)} eligible={len(ranked)}")
    return Selection(candidates, prioritize(ranked, submitted, now), skipped, limit)
