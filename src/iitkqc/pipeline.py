"""Coordinate a single publishing run. External clients are supplied by the CLI."""

from dataclasses import dataclass, field
from datetime import datetime

from iitkqc.editorial.cadence import (
    DAILY_TARGET,
    CadenceDecision,
    cadence_allows_score,
    decide_cadence,
)
from iitkqc.editorial.captions import caption_key
from iitkqc.editorial.diversity import (
    HISTORY_SIZE,
    IST,
    RankedPost,
    choose_next,
    close_contenders,
    time_slot,
)
from iitkqc.editorial.duplicates import content_key, near_duplicate
from iitkqc.editorial.review import moderate, review_summary
from iitkqc.editorial.selection import Selection, select_regular, submitted_today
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
    cadence: CadenceDecision | None = None

    def __post_init__(self) -> None:
        self.max_posts = 1 if self.cadence is not None else max(1, min(self.max_posts, 2))

    def run(self) -> bool:
        """Return false if a feed publication failed. No eligible work is a normal run."""
        if self.cadence is not None and not self.cadence.can_publish:
            print(
                f"Cadence hold. Reason={self.cadence.reason} posts_today={self.cadence.posts_today}"
            )
            return True
        return self._run(
            allow_reserve=self.cadence is not None
            and (self.cadence.night_date is not None or self.cadence.posts_today < DAILY_TARGET)
        )

    def _run(self, *, allow_reserve: bool) -> bool:
        night = self.cadence.night_date if self.cadence else None
        submissions = (
            self.sheet.pending_submissions(nightly=True)
            if night
            else self.sheet.pending_submissions()
        )
        if night and self.sheet.published_on(night):
            print("Nightly check complete. A confession was already published today.")
            return True
        if not submissions:
            if self.sheet.has_queue_repairs is True:
                self.sheet.save_queue()
            if allow_reserve and self._stage_reserve():
                print("Staged one reserve submission for fresh review.")
                return self._run(allow_reserve=False)
            if night:
                print(
                    "::warning::No confession published today. No pending or reserve submissions."
                )
            else:
                print("No pending submissions.")
            return True

        print(f"Pending submissions: {len(submissions)}")
        now = datetime.now(IST)
        entries = self.sheet.queue_entries
        priority = [post for post in submissions if post.force_post]
        regular = [post for post in submissions if not post.force_post]
        published = getattr(self.sheet, "published_content", {})
        history = getattr(self.sheet, "published_texts", [])
        unverified = getattr(self.sheet, "unverified_content", {})
        unverified_texts = getattr(self.sheet, "unverified_texts", [])
        published = published if isinstance(published, dict) else {}
        unverified = unverified if isinstance(unverified, dict) else {}
        history = history if isinstance(history, list) else []
        if isinstance(unverified_texts, list):
            history = [*history, *unverified_texts]
        priority_history = list(history)
        seen: set[str] = set()
        manual_candidates = []
        manual_skipped = []
        for post in priority:
            entry = entries[post.row_num]
            key = content_key(post.text)
            duplicate = key in published
            unknown = key in unverified
            similar = next(
                (row for row, text in priority_history if near_duplicate(post.text, text)), None
            )
            if duplicate or unknown or similar is not None:
                reason = (
                    "duplicate"
                    if duplicate
                    else "publication_unverified"
                    if unknown
                    else "near_duplicate"
                )
                entry.state = "pending" if duplicate else "review"
                if entry.decision != reason or entry.content_key != key:
                    entry.evaluated_at = now.isoformat(timespec="seconds")
                entry.decision = reason
                reference = published.get(key, unverified.get(key, similar or 0))
                entry.duplicate_of = reference if reference != post.row_num else 0
                entry.content_key = key
                entry.token = ""
                if duplicate:
                    manual_skipped.append(post.row_num)
            else:
                manual_candidates.append(post)
                priority_history.append((post.row_num, post.text))
        manual = moderate(self.reviewer, manual_candidates, seen, limit=self.max_posts)
        for post in manual_candidates:
            if post.review_decision:
                entry = entries[post.row_num]
                entry.decision = post.review_decision
                entry.evaluated_at = now.isoformat(timespec="seconds")
                entry.content_key = content_key(post.text)
                entry.token = ""
                manual_skipped.append(post.row_num)
        for post in manual:
            entry = entries[post.row_num]
            entry.state = "ready"
            entry.evaluated_at = now.isoformat(timespec="seconds")
            entry.category = post.category or ""
            entry.score = None
            entry.token = ""
            entry.decision = "manual_ready"
            entry.ratings = ""
            entry.content_key = content_key(post.text)

        selection = Selection([], [], [], 0)
        if regular and len(manual) < self.max_posts:

            def evaluate(pool: list[Confession], *, nightly: bool = False) -> Selection:
                return select_regular(
                    pool,
                    entries,
                    self.reviewer,
                    seen,
                    now,
                    published_content=published,
                    published_texts=[*history, *((post.row_num, post.text) for post in manual)],
                    unverified_content=unverified,
                    cadence=self.cadence,
                    nightly_pool=nightly,
                )

            if night:
                today, backlog, reserve = [], [], []
                for post in regular:
                    if post.from_reserve:
                        reserve.append(post)
                    elif submitted_today(entries[post.row_num], now):
                        today.append(post)
                    else:
                        backlog.append(post)
                for pool, nightly in ((today, True), (backlog, False), (reserve, True)):
                    if not pool:
                        continue
                    result = evaluate(pool, nightly=nightly)
                    result.skipped.extend(selection.skipped)
                    selection = result
                    if selection.ranked:
                        break
            else:
                selection = evaluate(regular)

        self.sheet.save_queue()
        skipped = [*manual_skipped, *selection.skipped]
        if self.cadence is not None and not self.cadence.window_open(datetime.now(IST)):
            print("The posting window closed during review.")
            return True
        if night and skipped:
            self.sheet.mark_skipped(skipped)
            skipped = []
        if manual or selection.ranked:
            if night:
                feed = self.poster.recent_feed_times()
                latest = decide_cadence(datetime.now(IST), feed)
                if (
                    not latest.can_publish
                    or latest.night_date != night
                    or latest.last_published_at != self.cadence.last_published_at
                ):
                    print("Nightly hold. Feed or publishing window changed during review.")
                    return True
            attempted, successful = self.publish_batch(
                manual, selection.ranked, regular_slots=selection.limit
            )
            if not successful:
                print("No posts succeeded. Leaving the batch pending.")
                return False
            complete = attempted == successful
            if skipped:
                self.sheet.mark_skipped(skipped)
            return complete

        if skipped:
            self.sheet.mark_skipped(skipped)
        if allow_reserve and self._stage_reserve():
            print("Staged one reserve submission for fresh review.")
            return self._run(allow_reserve=False)
        if night:
            print("::warning::No confession published today. No eligible submission after review.")
        else:
            self._share_summary(selection.candidates)
        return True

    def _stage_reserve(self) -> bool:
        if self.cadence is None or not self.cadence.window_open(datetime.now(IST)):
            return False
        keep_one = not self.cadence.drought and self.cadence.night_date is None
        return self.sheet.stage_reserve(keep_one=keep_one)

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
            self.sheet.queue_entries[post.row_num].decision = (
                "publish_uncertain"
                if uncertain
                else "media_review"
                if needs_review
                else "failed_attempts"
                if hold
                else "publish_failed"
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
            media_id = getattr(self.poster, "last_feed_media_id", "")
            if isinstance(media_id, str) and media_id:
                self.sheet.record_post(post, media_id=media_id)
            else:
                self.sheet.record_post(post)
        except Exception:
            print(
                f"Post is live. Reconcile sheet row {post.row_num} and the counter before retrying."
            )
            raise
        used_captions.add(key)
        print("Feed publication confirmed and recorded.")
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

        for item in remaining:
            if cadence_allows_score(item.score, self.cadence):
                continue
            now = datetime.now(IST)
            entry = self.sheet.queue_entries[item.post.row_num] if self.cadence else None
            if not (
                self.cadence
                and self.cadence.night_date == now.date()
                and self.cadence.can_publish
                and self.cadence.window_open(now)
                and entry
                and entry.decision == "nightly_approved"
                and (submitted_today(entry, now) or item.post.from_reserve)
                and item.score.weighted_score > 0
            ):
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
