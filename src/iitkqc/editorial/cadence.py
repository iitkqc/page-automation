"""Decide whether an Instagram feed can accept another scheduled post."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from iitkqc.editorial.diversity import IST, QUALITY_FLOOR, REVIEW_FLOOR
from iitkqc.models import ConfessionScore

DAILY_LIMIT = 3
DAILY_TARGET = 2
MIN_SPACING = timedelta(hours=2)
DROUGHT_AFTER = timedelta(hours=72)


@dataclass(frozen=True)
class CadenceDecision:
    can_publish: bool
    drought: bool
    posts_today: int
    last_published_at: datetime | None
    reason: str
    night_date: date | None = None

    def window_open(self, now: datetime) -> bool:
        local = now.astimezone(IST)
        if self.night_date is not None:
            return local.date() == self.night_date and is_night_window(local)
        return 9 <= local.hour < 21


def is_night_window(local: datetime) -> bool:
    return time(21) <= local.time() < time(23, 45)


def decide_cadence(now: datetime, feed_times: Iterable[datetime]) -> CadenceDecision:
    """Use actual publication times, regardless of which runner published them."""
    if now.utcoffset() is None:
        raise ValueError("Cadence requires a timezone-aware clock.")
    now = now.astimezone(IST)
    posts_today = 0
    last_published_at = None
    for published_at in feed_times:
        if published_at.utcoffset() is None:
            raise ValueError("Cadence requires timezone-aware feed timestamps.")
        published_at = published_at.astimezone(IST)
        if published_at > now:
            raise ValueError("Cadence received a future feed timestamp.")
        if published_at.date() == now.date():
            posts_today += 1
        if last_published_at is None or published_at > last_published_at:
            last_published_at = published_at

    elapsed = now - last_published_at if last_published_at is not None else None
    night = is_night_window(now)
    if not night and not 9 <= now.hour < 21:
        reason = "outside_daytime"
    elif posts_today >= DAILY_LIMIT:
        reason = "daily_cap"
    elif elapsed is not None and elapsed < MIN_SPACING:
        reason = "minimum_spacing"
    elif posts_today >= (1 if now.hour < 13 else DAILY_TARGET if now.hour < 18 else DAILY_LIMIT):
        reason = "waiting_for_slot"
    else:
        reason = "eligible"

    return CadenceDecision(
        can_publish=reason == "eligible",
        drought=elapsed is not None and elapsed >= DROUGHT_AFTER,
        posts_today=posts_today,
        last_published_at=last_published_at,
        reason=reason,
        night_date=now.date() if night else None,
    )


def cadence_allows_score(score: ConfessionScore, cadence: CadenceDecision | None) -> bool:
    if score.weighted_score >= QUALITY_FLOOR:
        return True
    return bool(
        cadence
        and cadence.can_publish
        and cadence.posts_today < DAILY_TARGET
        and score.weighted_score >= REVIEW_FLOOR
        and score.sendability >= 2
        and score.relatability >= 2
    )
