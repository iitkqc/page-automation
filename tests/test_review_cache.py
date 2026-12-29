import json
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from iitkqc.editorial.cache import ReviewCache
from iitkqc.models import Confession, ConfessionScore, PunchlinePlan


class ReviewCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = ReviewCache("offline-cache-key", "offline-model")
        self.source = Confession(
            timestamp="PRIVATE-TIME",
            row_num=98765,
            text="I looked everywhere for my cycle after class.\nIt was right beside me 🚲!",
        )
        self.approved = replace(
            self.source,
            category="campus_life",
            angle="humour",
            caption="Cycle की attendance पक्की है.",
            story_share_candidate=True,
            moderation_passed=True,
        )
        self.score = ConfessionScore(
            id=3,
            sendability=4,
            relatability=3,
            storytelling=2,
            emotional_impact=1,
            iitk_specificity=0,
        )
        self.token = self.cache.encode(self.approved, self.score)

    def assert_miss(self, token, *, post=None, cache=None):
        target = post or replace(self.source, caption="unchanged", story_review_reason="old note")
        before = deepcopy(target)
        self.assertIsNone((cache or self.cache).restore(target, token))
        self.assertEqual(target, before)

    def test_round_trip_only_stores_publication_fields_and_score(self):
        self.assertNotIn(self.token[0], "=+-@")
        for private in (
            "offline-cache-key",
            "offline-model",
            self.source.text[:20],
            self.source.timestamp,
            "story_review_reason",
            "rejection_reason",
        ):
            self.assertNotIn(private, self.token)
        target = replace(self.source, story_review_reason="old note")
        self.assertEqual(self.cache.restore(target, self.token), self.score)
        self.assertEqual(target, self.approved)

    def test_verified_debate_survives_cache_until_safety_instructions_change(self):
        token = self.cache.encode(replace(self.approved, angle="debate"), self.score)
        self.assertEqual(self.cache.restore(self.source, token), self.score)
        self.assertEqual(self.source.angle, "debate")
        for name in ("DEBATE_CHECK_PROMPT", "DEBATE_SCORING_PROMPT"):
            with self.subTest(name=name), patch(f"iitkqc.editorial.cache.{name}", "changed"):
                self.assert_miss(token)

    def test_reel_timing_is_checked_against_current_rules_and_suppresses_caption(self):
        plan = PunchlinePlan(
            format="punchline_reel",
            opening_end_sentence=1,
            reveal_start_sentence=2,
            suggested_duration_seconds=13,
            tone="dry",
        )
        token = self.cache.encode(replace(self.approved, presentation=plan), self.score)
        with patch("iitkqc.editorial.cache.timing_sentences", return_value=[]):
            self.assert_miss(token)
        self.assertEqual(self.cache.restore(self.source, token), self.score)
        self.assertEqual(self.source, replace(self.approved, presentation=plan, caption=""))

    def test_caption_is_filtered_before_storage_and_again_on_restore(self):
        for caption in ("@private", self.source.text, "I looked everywhere"):
            token = self.cache.encode(replace(self.approved, caption=caption), self.score)
            self.assertNotIn(caption, token)
        with patch("iitkqc.editorial.cache.clean_caption", return_value="") as clean:
            self.assertEqual(self.cache.restore(self.source, self.token), self.score)
            clean.assert_called_once_with(self.approved.caption, source=self.source.text)
            self.assertEqual(self.source.caption, "")

    def test_approval_is_bound_to_exact_submission_and_row(self):
        for change in (
            {"text": self.source.text + " "},
            {"text": self.source.text.swapcase()},
            {"text": self.source.text.replace("\n", " ")},
            {"timestamp": "different"},
            {"row_num": 98766},
            {"force_post": True},
        ):
            self.assert_miss(self.token, post=replace(self.source, **change))

    def test_model_credential_and_editorial_changes_invalidate_approval(self):
        self.assert_miss(self.token, cache=ReviewCache("different", "offline-model"))
        self.assert_miss(self.token, cache=ReviewCache("offline-cache-key", "different"))
        for rule in ("SCHEMA", "MODERATION_PROMPT", "SCORING_PROMPT"):
            with patch(f"iitkqc.editorial.cache.{rule}", "changed"):
                self.assert_miss(self.token)

    def test_tampering_and_malformed_tokens_are_misses(self):
        for original, changed in (
            ("campus_life", "wing_nostalgia"),
            ("humour", "heartfelt"),
            (self.approved.caption, "Another caption"),
            ("true", "false"),
            ('"sendability":4', '"sendability":1'),
        ):
            self.assertIn(original, self.token)
            self.assert_miss(self.token.replace(original, changed))
        for token in (None, 1, "", "=1+1", "é.{}", ".", self.token[:-1], self.token + " "):
            self.assert_miss(token)

    def test_even_authenticated_payloads_require_strict_validation(self):
        _, payload = self.token.split(".", 1)
        data = json.loads(payload)
        for change in (
            {"story_share_candidate": 1},
            {"rejection_reason": "unexpected"},
            {"score": {**data["score"], "storytelling": "3"}},
            {"presentation": {"opening_end_sentence": 1}},
        ):
            malformed = json.dumps({**data, **change})
            self.assert_miss(f"{self.cache._tag(self.source, malformed)}.{malformed}")

    def test_only_approved_regular_posts_with_valid_scores_can_be_signed(self):
        for change in (
            {"moderation_passed": False},
            {"moderation_passed": 1},
            {"story_review_reason": "rejected"},
            {"force_post": True},
        ):
            with self.assertRaises(ValueError):
                self.cache.encode(replace(self.approved, **change), self.score)
        with self.assertRaises(ValueError):
            self.cache.encode(self.approved, self.score.model_copy(update={"sendability": 5}))
        with self.assertRaises(ValueError):
            ReviewCache("", "offline-model")
