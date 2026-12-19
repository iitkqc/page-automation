import os
from datetime import datetime

from captions import caption_key
from content_taxonomy import normalize_category
from feed_diversity import (
    HISTORY_SIZE,
    IST,
    RankedPost,
    choose_next,
    close_contenders,
    time_slot,
)
from feed_memory import FeedMemory
from gemini_processor import GeminiProcessor
from google_form_reader import GoogleFormReader
from insta_poster import InstagramPoster
from model import Confession


class ConfessionAutomation:
    def __init__(self):
        """Initialize the confession automation system."""
        self.sheet_url = os.getenv("GOOGLE_SHEET_URL")
        self.credentials_json_base64 = os.getenv("GOOGLE_SHEETS_CREDENTIALS_FILE")
        self.instagram_page_id = os.getenv("INSTAGRAM_PAGE_ID")
        configured_post_limit = int(os.getenv("MAX_CONFESSION_PER_RUN") or 2)
        self.max_confession_per_run = max(1, min(configured_post_limit, 2))
        self.total_confessions_to_choose_from = 5
        self.feed_diversity = os.getenv("ENABLE_FEED_DIVERSITY", "").strip().lower() != "false"
        
        # Initialize components
        self.google_reader = None
        self.gemini_processor = None
        self.instagram_poster = None

    def setup_components(self):
        """Initialize all the required components."""
        try:
            # Initialize Google Form Reader
            self.google_reader = GoogleFormReader(self.sheet_url)

            # Initialize Instagram Poster
            self.instagram_poster = InstagramPoster()
            self.gemini_processor = None
            
            return True
            
        except Exception as e:
            print(f"Error setting up components: {e}")
            return False

    def ensure_gemini_processor(self) -> bool:
        """Every post needs a working moderation client, including manual picks."""
        if self.gemini_processor is not None:
            return True

        try:
            self.gemini_processor = GeminiProcessor()
            return True
        except Exception as e:
            print(f"Moderation unavailable ({type(e).__name__}). No posts will be published.")
            return False

    def setup_instagram_token(self):
        """Set up Instagram access token and refresh if needed."""
        token = self.google_reader.get_instagram_access_token()
        if not token:
            print("No Instagram access token found. Attempting to refresh...")
            return False
        
        os.environ['INSTAGRAM_ACCESS_TOKEN'] = token
        self.instagram_poster.access_token = token

        if datetime.now().day == 28:
            print("Refreshing Instagram access token...")
            new_token = self.instagram_poster.refresh_instagram_access_token()
            if new_token:
                self.google_reader.set_instagram_access_token(new_token)
                os.environ['INSTAGRAM_ACCESS_TOKEN'] = new_token
                self.instagram_poster.access_token = new_token
                print("Instagram access token refreshed successfully.")
                return True
            else:
                print("Failed to refresh Instagram access token. Exiting.")
                return False
        
        return True

    def process_confessions(self):
        """Main method to process confessions from start to finish."""
        print(f"Starting confession automation at {datetime.now()}")

        # Setup components
        if not self.setup_components():
            print("Failed to setup components. Exiting.")
            return

        # Setup Instagram token
        if not self.setup_instagram_token():
            print("Failed to setup Instagram token. Exiting.")
            return

        if not os.getenv('INSTAGRAM_ACCESS_TOKEN'):
            print("No Instagram access token found. Please set it in the Google Sheet.")
            return
        
        # Read confessions from the sheet
        new_confessions = self.google_reader.get_latest_confessions_from_sheet()
        print(f"Found {len(new_confessions)} new confessions from sheet.")

        if not new_confessions:
            print("No new confessions found in the Google Sheet.")
            return

        priority = [item for item in new_confessions if item.force_post]
        regular = [item for item in new_confessions if not item.force_post]
        batch_size = self.total_confessions_to_choose_from
        if not priority and len(regular) < batch_size:
            print(f"Waiting for {batch_size} regular submissions. Found {len(regular)}.")
            return
        if not self.ensure_gemini_processor():
            return

        # Manual priority bypasses ranking, never the safety check. Do not publish
        # or update statuses until all required model responses have validated.
        seen_text = set()
        manual_posts = self.moderate_confessions(
            priority, seen_text, max_approved=self.max_confession_per_run
        )
        remaining_slots = self.max_confession_per_run - len(manual_posts)
        ai_candidates = []
        ranked = []
        if remaining_slots and len(regular) >= batch_size:
            ai_candidates = regular[-batch_size:]
            approved = self.moderate_confessions(ai_candidates, seen_text)
            ranked = self.gemini_processor.rank_eligible(approved)

        attempted_rows = set()
        if manual_posts or ranked:
            attempted_rows, successful_rows = self.schedule_posts(manual_posts, ranked)
            if not successful_rows:
                print("No posts succeeded. Leaving the batch pending for retry.")
                return
            published = True
        else:
            print("No confessions ready for posting.")
            published = bool(ai_candidates) and self.post_ai_rejection_summary_story(ai_candidates)

        # A valid all-rejected batch would otherwise be the same five rows every
        # run. Never close a failed publication or a held manual row as rejected.
        for item in ai_candidates:
            if item.row_num not in attempted_rows:
                self.google_reader.mark_confession_as_processed(item.row_num, 0)

        if published:
            self.instagram_poster.delete_all_assets()
        print(f"Confession automation finished at {datetime.now()}")

    def moderate_confessions(
        self,
        new_confessions: list[Confession],
        seen_text: set[str] | None = None,
        *,
        max_approved: int | None = None,
    ) -> list[Confession]:
        """Apply the same independent safety decision to priority and regular posts."""
        if seen_text is None:
            seen_text = set()
        approved = []
        for confession in new_confessions:
            confession.moderation_passed = False
            confession.presentation = None
            key = " ".join(confession.text.casefold().split())
            if not key or key in seen_text:
                continue
            if not confession.force_post and len(confession.text) < 60:
                confession.rejection_reason = "It felt too brief and underdeveloped for the feed."
                confession.story_review_reason = ""
                continue

            seen_text.add(key)
            result = self.gemini_processor.moderate_and_shortlist_confession(confession.text)
            if result.is_safe is not True:
                confession.rejection_reason = result.rejection_reason.strip()
                confession.story_review_reason = result.story_review_reason.strip()
                continue

            confession.moderation_passed = True
            confession.sentiment = result.sentiment
            confession.category = result.category
            confession.angle = (result.angle or "other").strip().casefold()
            confession.presentation = result.presentation
            confession.caption = result.caption or ""
            confession.story_share_candidate = result.story_share_candidate
            confession.rejection_reason = ""
            confession.story_review_reason = ""
            approved.append(confession)
            if len(approved) == max_approved:
                break

        if new_confessions:
            print(f"Moderation approved {len(approved)} submissions.")
        return approved

    def normalize_story_review_reason(self, reason: str) -> str:
        """Normalize AI-written story-review text so it can be pasted directly onto Story slides."""
        if not reason:
            return ""

        cleaned = " ".join(reason.replace("\r", " ").split())
        cleaned = cleaned.replace(" .", ".").replace(" ,", ",")
        return cleaned.strip()

    def build_ai_rejection_story_text(self, ai_candidates: list[Confession]) -> str:
        """Build the rejection story directly from AI-generated review notes."""
        story_review_reasons = [
            self.normalize_story_review_reason(confession.story_review_reason or "")
            for confession in ai_candidates
            if self.normalize_story_review_reason(confession.story_review_reason or "")
        ]
        if len(story_review_reasons) < 2:
            return ""

        unique_reasons = []
        seen_reasons = set()
        for reason in story_review_reasons:
            dedupe_key = reason.lower()
            if dedupe_key in seen_reasons:
                continue
            seen_reasons.add(dedupe_key)
            unique_reasons.append(reason)

        if len(unique_reasons) < 2:
            return ""

        return "\n\n".join(unique_reasons[:2])

    def post_ai_rejection_summary_story(self, ai_candidates: list[Confession]) -> bool:
        """Best-effort story share summarizing why some AI-reviewed confessions were skipped."""
        story_text = self.build_ai_rejection_story_text(ai_candidates)
        if not story_text:
            print("Skipping AI rejection summary story because there was no strong audience-facing angle.")
            return False

        # These notes came from rejected submissions. Check the exact combined
        # text separately before it can be displayed in a public Story.
        review = self.gemini_processor.moderate_and_shortlist_confession(story_text, allow_reel=False)
        if review.is_safe is not True:
            print("Skipping rejection summary because it did not pass moderation.")
            return False

        print("Posting AI rejection summary story...")
        return self.instagram_poster.share_text_story(
            story_text,
            public_id_suffix=f"ai_rejection_summary_{int(datetime.now().timestamp())}",
        )

    def schedule_posts(
        self, manual: list[Confession], ranked: list[RankedPost] | None = None
    ) -> tuple[set[int], set[int]]:
        """Return attempted and successful rows separately so failures stay pending."""
        remaining = list(ranked or [])
        if any(post.moderation_passed is not True for post in manual) or any(
            item.post.moderation_passed is not True for item in remaining
        ):
            raise RuntimeError("Cannot publish a submission without moderation approval.")

        history = None
        backup = FeedMemory(os.getenv("MEM0_API_KEY") if self.feed_diversity else None)
        if self.feed_diversity:
            try:
                history = self.google_reader.load_feed_history()
            except Exception as exc:  # noqa: BLE001 - optional storage must not block publishing
                print(f"Feed history unavailable ({type(exc).__name__}). Trying optional backup.")
        recent = history or backup.load()
        attempted_rows = set()
        successful_rows = set()
        used_captions = set()
        attempts = min(self.max_confession_per_run, len(manual) + len(remaining))

        for i in range(attempts):
            if i < len(manual):
                post = manual[i]
            else:
                slot = time_slot(datetime.now(IST))
                leader = remaining[0]
                pool_size = len(close_contenders(remaining))
                pick = choose_next(remaining, recent, slot) if self.feed_diversity else leader
                remaining.remove(pick)
                post = pick.post
                score = pick.score
                gap = leader.score.weighted_score - score.weighted_score
                print(
                    f"Selected candidate {score.id}: {score.weighted_score:.2f}/100 "
                    f"(sendability={score.sendability}, relatability={score.relatability}, "
                    f"storytelling={score.storytelling}, emotional_impact={score.emotional_impact}, "
                    f"iitk_specificity={score.iitk_specificity}). "
                    f"slot={slot} contenders={pool_size} changed={pick is not leader} gap={gap:.2f}"
                )

            print(f"Attempting to schedule post {i + 1}/{attempts}...")
            attempted_rows.add(post.row_num)
            post.count = self.google_reader.get_count() + 1
            key = caption_key(post.caption)
            if key in used_captions:
                post.caption = ""
            try:
                published = self.instagram_poster.schedule_instagram_post(post)
            except Exception as exc:  # noqa: BLE001 - isolate each publishing attempt
                print(f"Post failed ({type(exc).__name__}). Leaving status unchanged.")
                continue
            if not published:
                print("Publication failed. Leaving status unchanged.")
                continue

            successful_rows.add(post.row_num)
            used_captions.add(key)
            self.google_reader.increment_count()
            self.google_reader.mark_confession_as_processed(
                post.row_num, 1, clear_manual_post=post.force_post
            )
            if self.feed_diversity:
                topic = normalize_category(post.category)
                repeated = recent[0] == topic if recent else "unknown"
                print(f"Feed published. manual={post.force_post} adjacent_repeat={repeated}")
                recent = [topic, *recent[:HISTORY_SIZE - 1]]
                if history is not None:
                    try:
                        self.google_reader.save_feed_history(recent)
                    except Exception as exc:  # noqa: BLE001 - the feed post is already live
                        print(f"Feed history write failed ({type(exc).__name__}). Post is live.")

        if successful_rows and self.feed_diversity:
            backup.save(recent)
        return attempted_rows, successful_rows


def main():
    """Main function to run the confession automation."""
    automation = ConfessionAutomation()
    automation.process_confessions()

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv() # Load environment variables for local testing
    main()
