"""Coordinate a single publishing run. External clients are supplied by the CLI."""

from dataclasses import dataclass, field
from datetime import datetime

from iitkqc.editorial.captions import caption_key
from iitkqc.editorial.diversity import (
    HISTORY_SIZE,
    IST,
    QUALITY_FLOOR,
    RankedPost,
    choose_next,
    close_contenders,
    time_slot,
)
from iitkqc.editorial.review import moderate, review_summary
from iitkqc.editorial.selection import Selection, select_regular
from iitkqc.editorial.topics import normalize_category
from iitkqc.integrations.instagram import InstagramPoster
from iitkqc.integrations.memory import FeedMemory
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.integrations.sheets import SubmissionSheet
from iitkqc.media.renderer import MAX_SUMMARY_STORY_CHARS, MediaReviewRequired
from iitkqc.models import Confession

MAX_REGULAR_ATTEMPTS = 3


@dataclass
class Pipeline:
    sheet: SubmissionSheet
    poster: InstagramPoster
    reviewer: NvidiaReviewer
    max_posts: int = 2
    diversity: bool = True
    memory: FeedMemory = field(default_factory=lambda: FeedMemory(None))

    def __post_init__(self) -> None:
        self.max_posts = max(1, min(self.max_posts, 2))

    def run(self) -> bool:
        """Return false if a feed publication failed. No eligible work is a normal run."""
        submissions = self.sheet.pending_submissions()
        if not submissions:
            print("No pending submissions.")
            return True

        now = datetime.now(IST)
        entries = self.sheet.queue_entries
        priority = [post for post in submissions if post.force_post]
        regular = [post for post in submissions if not post.force_post]
        seen: set[str] = set()
        manual = moderate(self.reviewer, priority, seen, limit=self.max_posts)
        for post in manual:
            entry = entries[post.row_num]
            entry.state = "ready"
            entry.evaluated_at = now.isoformat(timespec="seconds")
            entry.category = post.category or ""
            entry.score = None
            entry.token = ""

        selection = Selection([], [], [], 0)
        if regular and len(manual) < self.max_posts:
            selection = select_regular(regular, entries, self.reviewer, seen, now)

        self.sheet.save_queue()
        if manual or selection.ranked:
            attempted, successful = self.publish_batch(
                manual, selection.ranked, regular_slots=selection.limit
            )
            if not successful:
                print("No posts succeeded. Leaving the batch pending.")
                return False
            complete = attempted == successful
        else:
            self._share_summary(selection.candidates)
            complete = True

        if selection.skipped:
            self.sheet.mark_skipped(selection.skipped)
        return complete

    def _share_summary(self, candidates: list[Confession]) -> None:
        text = review_summary(candidates)
        if not text or len(text) > MAX_SUMMARY_STORY_CHARS:
            return
        review = self.reviewer.review(text, allow_reel=False)
        if review.is_safe is True:
            self.poster.share_text_story(text)

    def _history(self) -> tuple[list[str], bool]:
        """Only write to a history tab that was recognized or confirmed absent."""
        if not self.diversity:
            return [], False
        try:
            topics = self.sheet.load_feed_history()
        except Exception as exc:
            print(f"Feed history unavailable ({type(exc).__name__}). Trying optional backup.")
            topics = None
        return topics or self.memory.load(), topics is not None

    def _next(self, ranked: list[RankedPost], recent: list[str]) -> Confession:
        slot = time_slot(datetime.now(IST))
        leader = ranked[0]
        pick = choose_next(ranked, recent, slot) if self.diversity else leader
        score = pick.score
        gap = leader.priority_score - pick.priority_score
        print(
            f"Selected candidate {score.id}: {score.weighted_score:.2f}/100 "
            f"(sendability={score.sendability}, relatability={score.relatability}, "
            f"storytelling={score.storytelling}, emotional_impact={score.emotional_impact}, "
            f"iitk_specificity={score.iitk_specificity}). "
            f"age_bonus={pick.age_bonus} slot={slot} contenders={len(close_contenders(ranked))} changed={pick is not leader} gap={gap:.2f}"
        )
        ranked.remove(pick)
        return pick.post

    def _publish(self, post: Confession, used_captions: set[str]) -> bool:
        post.count = self.sheet.get_count() + 1
        key = caption_key(post.caption)
        if key in used_captions:
            post.caption = ""
        self.sheet.begin_attempt(post)
        needs_review = False
        try:
            published = self.poster.publish_confession(post)
        except MediaReviewRequired:
            published = False
            needs_review = True
        except Exception as exc:
            print(f"Publication failed ({type(exc).__name__}).")
            published = False
        if not published:
            uncertain = self.poster.publication_uncertain is True
            hold = not post.force_post and (
                needs_review
                or self.sheet.queue_entries[post.row_num].attempts >= MAX_REGULAR_ATTEMPTS
            )
            self.sheet.record_failure(post, uncertain=uncertain, review=hold)
            if uncertain:
                print(f"Reconcile sheet row {post.row_num} with Instagram before retrying.")
                raise RuntimeError("Publication outcome unknown")
            if hold:
                print(f"Publication needs review. Holding row {post.row_num} for an editor.")
            else:
                print("Publication failed. Keeping the row for a later attempt.")
            return False

        try:
            self.sheet.record_post(post)
        except Exception:
            print(
                f"Post is live. Reconcile sheet row {post.row_num} and the counter before retrying."
            )
            raise
        used_captions.add(key)
        return True

    def publish_batch(
        self,
        manual: list[Confession],
        ranked: list[RankedPost] | None = None,
        *,
        regular_slots: int = 2,
    ) -> tuple[set[int], set[int]]:
        """Track attempts separately so a failed post is never marked as skipped."""
        remaining = list(ranked or [])
        if any(post.moderation_passed is not True for post in manual) or any(
            item.post.moderation_passed is not True for item in remaining
        ):
            raise RuntimeError("Cannot publish a submission without moderation approval.")

        if any(item.score.weighted_score < QUALITY_FLOOR for item in remaining):
            raise RuntimeError("Cannot automatically publish a below-threshold submission.")

        recent, writable = self._history()
        attempted: set[int] = set()
        successful: set[int] = set()
        captions: set[str] = set()
        attempt_limit = min(self.max_posts, len(manual) + min(len(remaining), regular_slots))
        for index in range(attempt_limit):
            post = manual[index] if index < len(manual) else self._next(remaining, recent)
            attempted.add(post.row_num)
            if not self._publish(post, captions):
                continue
            successful.add(post.row_num)
            if self.diversity:
                topic = normalize_category(post.category)
                repeated = recent[0] == topic if recent else "unknown"
                print(f"Feed published. manual={post.force_post} adjacent_repeat={repeated}")
                recent = [topic, *recent[: HISTORY_SIZE - 1]]
                if writable:
                    try:
                        self.sheet.save_feed_history(recent)
                    except Exception as exc:
                        print(f"Feed history write failed ({type(exc).__name__}). Post is live.")

        if successful and self.diversity:
            self.memory.save(recent)
        return attempted, successful
