"""Review candidates before handing any part of a batch to the publisher."""

from iitkqc.editorial.duplicates import normalized_text
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.models import Confession

MIN_REGULAR_LENGTH = 60


def moderate(
    reviewer: NvidiaReviewer,
    submissions: list[Confession],
    seen: set[str],
    *,
    limit: int | None = None,
) -> list[Confession]:
    approved = []
    for post in submissions:
        post.moderation_passed = False
        post.presentation = None
        post.story_review_reason = ""
        post.review_decision = ""
        key = normalized_text(post.text)
        if not key or key in seen:
            post.review_decision = "duplicate"
            continue
        if not post.force_post and len(post.text) < MIN_REGULAR_LENGTH:
            post.review_decision = "too_short"
            continue

        seen.add(key)
        review = reviewer.review(post.text)
        if review.is_safe is not True:
            post.review_decision = review.safety_issues[0] if review.safety_issues else "unsafe"
            post.story_review_reason = review.story_review_reason.strip()
            continue

        post.moderation_passed = True
        post.category = review.category
        post.angle = (review.angle or "other").strip().casefold()
        post.presentation = review.presentation
        post.caption = review.caption or ""
        post.story_share_candidate = review.story_share_candidate
        approved.append(post)
        if len(approved) == limit:
            break
    return approved


def review_summary(submissions: list[Confession]) -> str:
    """A public reminder needs two different notes and its own safety check."""
    reasons: dict[str, str] = {}
    for post in submissions:
        text = " ".join(post.story_review_reason.split())
        text = text.replace(" .", ".").replace(" ,", ",")
        if text:
            reasons.setdefault(text.casefold(), text)
        if len(reasons) == 2:
            return "\n\n".join(reasons.values())
    return ""
