"""Rank the daytime queue or select the best approved submission from today."""

import json
from dataclasses import dataclass
from datetime import datetime
from itertools import batched

from iitkqc.editorial.cadence import CadenceDecision, cadence_allows_score
from iitkqc.editorial.diversity import (
    EXCEPTIONAL_SCORE,
    IST,
    QUALITY_FLOOR,
    REVIEW_FLOOR,
    RankedPost,
    prioritize,
    regular_limit,
)
from iitkqc.editorial.duplicates import content_key, near_duplicate, normalized_text
from iitkqc.editorial.review import MIN_REGULAR_LENGTH, moderate
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.integrations.queue_tab import QueueEntry
from iitkqc.models import Confession, ConfessionScore

WINDOW_SIZE = 5
MAX_LOCAL_SCAN = 50


@dataclass
class Selection:
    candidates: list[Confession]
    ranked: list[RankedPost]
    skipped: list[int]
    limit: int


def submitted_today(entry: QueueEntry, now: datetime) -> bool:
    if not entry.submitted_at:
        return False
    submitted = datetime.fromisoformat(entry.submitted_at).astimezone(IST)
    return submitted.date() == now.date() and submitted <= now


def select_regular(
    regular: list[Confession],
    entries: dict[int, QueueEntry],
    reviewer: NvidiaReviewer,
    seen: set[str],
    now: datetime,
    *,
    published_content: dict[str, int] | None = None,
    published_texts: list[tuple[int, str]] | None = None,
    unverified_content: dict[str, int] | None = None,
    cadence: CadenceDecision | None = None,
    nightly_pool: bool = False,
) -> Selection:
    """Local exclusions and retained review holds use no model slots."""
    if nightly_pool and (
        not cadence
        or cadence.night_date != now.date()
        or not cadence.window_open(now)
        or not cadence.can_publish
    ):
        raise ValueError("Nightly selection requires an open evening window.")
    published = published_content or {}
    unverified = unverified_content or {}
    history = list(published_texts or [])
    scores: dict[int, ConfessionScore] = {}
    candidates = []
    fresh = []
    excluded = {}
    skipped = []
    size = 0
    for post in reversed(regular):
        number = post.row_num
        entry = entries[number]
        today = submitted_today(entry, now)
        if nightly_pool and not (today or post.from_reserve):
            continue
        key = content_key(post.text)
        content_changed = bool(entry.content_key and entry.content_key != key)
        legacy_hold = (
            not entry.decision and entry.score is not None and entry.score >= QUALITY_FLOOR
        )
        if (
            entry.state == "review"
            and (entry.decision in {"media_review", "failed_attempts"} or legacy_hold)
            and not content_changed
        ):
            continue
        if entry.decision == "nightly_hold" and not (today or post.from_reserve or content_changed):
            entry.decision = "low_score"
            entry.token = ""
            skipped.append(number)
            continue
        score = reviewer.cache.restore(post, entry.token) if entry.token else None
        if (
            score is not None
            and entry.state == "review"
            and not nightly_pool
            and entry.decision in {"", "quality_review", "nightly_hold"}
            and not cadence_allows_score(score, cadence)
        ):
            continue
        if (
            entry.state == "review"
            and (
                entry.decision == "near_duplicate"
                or entry.decision == "publication_unverified"
                and key in unverified
            )
            and entry.content_key == key
        ):
            continue
        if entry.token and score is None:
            entry.token = ""
        if content_changed:
            entry.attempts = 0
        candidates.append(post)
        entry.duplicate_of = 0
        text = normalized_text(post.text)
        if len(post.text) < MIN_REGULAR_LENGTH:
            excluded[number] = "too_short"
        elif not text or text in seen or key in published:
            excluded[number] = "duplicate"
            entry.duplicate_of = published.get(key, 0)
        elif key in unverified:
            excluded[number] = "publication_unverified"
            entry.duplicate_of = unverified[key]
        else:
            match = next(
                (row for row, previous in history if near_duplicate(post.text, previous)), None
            )
            if match is not None:
                excluded[number] = "near_duplicate"
                entry.duplicate_of = match
            else:
                seen.add(text)
                history.append((number, post.text))
                size += 1
                if score is None:
                    fresh.append(post)
                else:
                    scores[number] = score
        if not nightly_pool and (size == WINDOW_SIZE or len(candidates) == MAX_LOCAL_SCAN):
            break
    candidates.reverse()
    fresh.reverse()

    approved = moderate(reviewer, fresh, set())
    for batch in batched(approved, WINDOW_SIZE):
        for score in reviewer.rank_confessions(list(batch)):
            post = batch[score.id - 1]
            scores[post.row_num] = score
            entries[post.row_num].token = reviewer.cache.encode(post, score)

    ranked = []
    fallback = []
    submitted = {}
    for index, post in enumerate(candidates, 1):
        number = post.row_num
        entry = entries[number]
        score = scores.get(number)
        if post in fresh or number in excluded:
            entry.evaluated_at = now.isoformat(timespec="seconds")
        entry.content_key = content_key(post.text)
        entry.score = score.weighted_score if score else None
        entry.ratings = json.dumps(score.model_dump(exclude={"id"})) if score else ""
        entry.category = (post.category or "") if score else ""
        reason = excluded.get(number) or post.review_decision
        if entry.duplicate_of == number:
            entry.duplicate_of = 0
        if reason in {"near_duplicate", "publication_unverified"}:
            entry.state = "review"
            entry.decision = reason
            entry.token = ""
        elif (
            cadence
            and score
            and 0 < score.weighted_score < REVIEW_FLOOR
            and (submitted_today(entry, now) or post.from_reserve)
        ):
            entry.state = "review"
            entry.decision = "nightly_hold"
            if nightly_pool:
                fallback.append(RankedPost(post, score.model_copy(update={"id": index})))
        elif not score or score.weighted_score < REVIEW_FLOOR:
            skipped.append(number)
            entry.token = ""
            entry.state = "pending"
            entry.decision = reason or ("low_score" if score else "unsafe")
        elif score.weighted_score < QUALITY_FLOOR:
            entry.state = "review"
            entry.decision = "quality_review"
            if nightly_pool or cadence_allows_score(score, cadence):
                fallback.append(RankedPost(post, score.model_copy(update={"id": index})))
                if entry.submitted_at:
                    submitted[number] = datetime.fromisoformat(entry.submitted_at)
        else:
            entry.state = "ready"
            entry.decision = "ready"
            ranked.append(RankedPost(post, score.model_copy(update={"id": index})))
            if entry.submitted_at:
                submitted[number] = datetime.fromisoformat(entry.submitted_at)

    if nightly_pool:
        ordered = sorted(
            ranked + fallback,
            key=lambda item: (item.score.weighted_score, item.score.sendability),
            reverse=True,
        )
        print(f"Nightly review: candidates={len(candidates)} eligible={len(ordered)}")
        for item in ordered:
            if cadence_allows_score(item.score, cadence):
                return Selection(candidates, [item], skipped, 1)
            post = item.post
            entry = entries[post.row_num]
            if moderate(reviewer, [post], set()):
                entry.decision = "nightly_approved"
                return Selection(candidates, [item], skipped, 1)
            entry.decision = post.review_decision or "unsafe"
            entry.evaluated_at = now.isoformat(timespec="seconds")
            entry.category = ""
            entry.token = ""
            entry.score = None
            entry.ratings = ""
            skipped.append(post.row_num)
        return Selection(candidates, [], skipped, 0)

    ranked = ranked or fallback
    limit = regular_limit(size, ranked)
    if size == 3 and limit == 2:
        ranked = [item for item in ranked if item.score.weighted_score >= EXCEPTIONAL_SCORE]
    print(
        f"Regular window={len(candidates)} new reviews={len(fresh)} "
        f"eligible={len(ranked)} local_exclusions={len(excluded)}"
    )
    return Selection(candidates, prioritize(ranked, submitted, now), skipped, limit)
