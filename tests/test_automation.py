"""Exercise the real moderation and selection flow without contacting any service."""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from itertools import chain, repeat
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import httpx
from openai import APIConnectionError

from gemini_processor import GeminiProcessor
from insta_poster import InstagramPoster
from main import ConfessionAutomation
from model import Confession


def row(number, manual=False):
    return Confession(
        timestamp=f"t{number}",
        row_num=number,
        text=f"Entry-{number}: An ordinary campus memory about sharing chai after the last tutorial.",
        force_post=manual,
    )


def moderation(number, safe=True):
    return {
        "is_safe": safe,
        "rejection_reason": "" if safe else "Unsafe",
        "sentiment": "Positive",
        "category": "wing_nostalgia",
        "caption": f"Tutorial {number} ended at the chai stall." if safe else "",
        "story_share_candidate": bool(safe and number == 13),
        "story_review_reason": "",
    }


def scores(*ratings):
    # The provider can return evaluations out of order.
    evaluations = [
        {
            "id": i,
            "sendability": value,
            "relatability": 3,
            "storytelling": 3,
            "emotional_impact": 3,
            "iitk_specificity": 3,
        }
        for i, value in enumerate(ratings, 1)
    ]
    return {"scores": evaluations[::-1]}


def completion(body):
    message = SimpleNamespace(content=json.dumps(body))
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "NVIDIA_API_KEY": "offline",
                    "INSTAGRAM_ACCESS_TOKEN": "offline",
                    "MAX_CONFESSION_PER_RUN": "9",
                },
                clear=True,
            )
        )
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch("gemini_processor.OpenAI"))
        self.build_app()
        self.regular = [row(i) for i in range(10, 15)]

    def build_app(self):
        self.app = ConfessionAutomation()
        self.app.setup_components = Mock(return_value=True)
        self.app.setup_instagram_token = Mock(return_value=True)
        self.app.gemini_processor = GeminiProcessor()
        self.create = self.app.gemini_processor.client.chat.completions.create
        self.sheet = self.app.google_reader = Mock()
        self.sheet.get_count.return_value = 100
        self.sheet.load_feed_history.return_value = []
        self.poster = self.app.instagram_poster = Mock()
        self.poster.schedule_instagram_post.return_value = True

    def run_batch(self, rows, *answers):
        self.sheet.get_latest_confessions_from_sheet.return_value = rows
        if answers:
            # On a validation retry, return the same malformed provider response.
            self.create.side_effect = chain(map(completion, answers), repeat(completion(answers[-1])))
        self.app.process_confessions()

    def assert_no_publication_or_writes(self):
        self.poster.schedule_instagram_post.assert_not_called()
        self.poster.share_text_story.assert_not_called()
        self.sheet.mark_confession_as_processed.assert_not_called()
        self.sheet.increment_count.assert_not_called()
        self.sheet.save_feed_history.assert_not_called()

    def test_only_safe_regular_entries_compete_for_remaining_slot(self):
        rows = [row(20, manual=True), row(21, manual=True), *self.regular]
        reviews = [moderation(c.row_num, c.row_num not in {21, 11}) for c in rows]
        self.run_batch(rows, *reviews, scores(1, 2, 4, 3))
        self.assertEqual(self.create.call_count, 8)
        approved = [c for c in self.regular if c.row_num != 11]
        self.assertEqual(
            json.loads(self.create.call_args.kwargs["messages"][1]["content"]),
            {"candidates": [{"id": i, "text": c.text} for i, c in enumerate(approved, 1)]},
        )
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list,
            [call(rows[0]), call(self.regular[3])],
        )
        winner = self.regular[3]
        self.assertEqual(rows[0].caption, "Tutorial 20 ended at the chai stall.")
        self.assertEqual(winner.caption, "Tutorial 13 ended at the chai stall.")
        self.assertTrue(winner.story_share_candidate)
        self.sheet.mark_confession_as_processed.assert_any_call(20, 1, clear_manual_post=True)
        self.sheet.mark_confession_as_processed.assert_any_call(13, 1, clear_manual_post=False)

    def test_top_two_post_in_rank_order_even_with_higher_configured_limit(self):
        reviews = [moderation(c.row_num) for c in self.regular]
        self.run_batch(self.regular, *reviews, scores(2, 4, 1, 3, 2))
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list,
            [call(self.regular[1]), call(self.regular[3])],
        )
        self.assertEqual(self.sheet.increment_count.call_count, 2)

    def run_close_scores_with_recent_wing_post(self):
        self.sheet.load_feed_history.return_value = ["wing_nostalgia", "campus_life", "fest_energy"]
        reviews = [moderation(c.row_num) for c in self.regular]
        reviews[1]["category"] = reviews[2]["category"] = "mess rant"
        batch = scores(4, 4, 4, 2, 1)
        # Both mess entries score 78.75, exactly five points below the wing entry.
        for score in batch["scores"]:
            if score["id"] in (2, 3):
                score["relatability"] = 2
        self.run_batch(self.regular, *reviews, batch)

    def test_prior_history_and_each_success_change_the_next_pick(self):
        self.run_close_scores_with_recent_wing_post()
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list,
            [call(self.regular[1]), call(self.regular[0])],
        )
        self.assertEqual(
            self.sheet.save_feed_history.call_args_list,
            [
                call(["mess_disaster", "wing_nostalgia", "campus_life"]),
                call(["wing_nostalgia", "mess_disaster", "wing_nostalgia"]),
            ],
        )

    def test_failed_regular_pick_uses_one_attempt_and_keeps_its_row_pending(self):
        self.poster.schedule_instagram_post.side_effect = [False, True]
        self.run_close_scores_with_recent_wing_post()
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list,
            [call(self.regular[1]), call(self.regular[2])],
        )
        self.sheet.save_feed_history.assert_called_once_with(
            ["mess_disaster", "wing_nostalgia", "campus_life"]
        )
        self.sheet.increment_count.assert_called_once_with()
        statuses = self.sheet.mark_confession_as_processed.call_args_list
        self.assertNotIn(11, [update.args[0] for update in statuses])
        self.assertIn(call(12, 1, clear_manual_post=False), statuses)

    def test_only_confirmed_manual_post_breaks_regular_tie(self):
        for success, winner in ((True, 1), (False, 0)):
            with self.subTest(manual_success=success):
                self.build_app()
                self.sheet.load_feed_history.return_value = ["mess_disaster"]
                self.poster.schedule_instagram_post.side_effect = [success, True]
                priority = row(20, manual=True)
                reviews = [moderation(c.row_num) for c in self.regular]
                reviews[1]["category"] = "mess_disaster"
                self.run_batch(
                    [priority, *self.regular], moderation(20), *reviews, scores(4, 4, 1, 2, 3)
                )
                self.assertEqual(
                    self.poster.schedule_instagram_post.call_args_list,
                    [call(priority), call(self.regular[winner])],
                )
                saves = [call(["wing_nostalgia", "mess_disaster"])]
                if success:
                    saves.append(call(["mess_disaster", "wing_nostalgia", "mess_disaster"]))
                else:
                    statuses = self.sheet.mark_confession_as_processed.call_args_list
                    self.assertNotIn(20, [update.args[0] for update in statuses])
                self.assertEqual(self.sheet.save_feed_history.call_args_list, saves)

    def run_tied_second_slot(self):
        reviews = [moderation(c.row_num) for c in self.regular]
        reviews[2]["category"] = "mess_disaster"
        self.run_batch(self.regular, *reviews, scores(4, 3, 3, 1, 2))

    def test_unreadable_history_uses_only_this_run_without_overwriting_history(self):
        self.sheet.load_feed_history.return_value = None
        self.run_tied_second_slot()
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list,
            [call(self.regular[0]), call(self.regular[2])],
        )
        self.sheet.save_feed_history.assert_not_called()

    def test_disabled_diversity_keeps_score_order_without_history_access(self):
        os.environ["ENABLE_FEED_DIVERSITY"] = "false"
        self.build_app()
        self.run_tied_second_slot()
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list,
            [call(self.regular[0]), call(self.regular[1])],
        )
        self.sheet.load_feed_history.assert_not_called()
        self.sheet.save_feed_history.assert_not_called()

    def test_history_errors_never_stop_or_retry_published_posts(self):
        for failure in ("load_feed_history", "save_feed_history"):
            with self.subTest(operation=failure):
                self.build_app()
                getattr(self.sheet, failure).side_effect = RuntimeError("PRIVATE ERROR")
                self.run_tied_second_slot()
                self.assertNotIn("PRIVATE ERROR", self.output.getvalue())
                self.assertEqual(
                    self.poster.schedule_instagram_post.call_args_list,
                    [call(self.regular[0]), call(self.regular[2])],
                )
                self.assertEqual(self.sheet.increment_count.call_count, 2)
                if failure == "load_feed_history":
                    self.sheet.save_feed_history.assert_not_called()

    def test_first_slot_uses_moderation_angle_without_more_model_calls(self):
        self.app.max_confession_per_run = 1
        reviews = [moderation(c.row_num) for c in self.regular]
        reviews[1]["angle"] = "Discussion"
        with patch("main.time_slot", return_value="lunch"):
            self.run_batch(self.regular, *reviews, scores(4, 4, 2, 2, 1))
        self.poster.schedule_instagram_post.assert_called_once_with(self.regular[1])
        self.assertEqual(self.create.call_count, 6)
        self.assertIn("contenders=2 changed=True gap=0.00", self.output.getvalue())
        self.assertNotIn("angle", self.create.call_args.kwargs["messages"][1]["content"])

    def test_zero_score_cannot_fill_a_slot_for_variety(self):
        reviews = [moderation(c.row_num, c.row_num < 12) for c in self.regular]
        reviews[1]["category"] = "mess_disaster"
        batch = scores(4, 0)
        batch["scores"][0].update(
            relatability=0, storytelling=0, emotional_impact=0, iitk_specificity=0
        )
        self.run_batch(self.regular, *reviews, batch)
        self.poster.schedule_instagram_post.assert_called_once_with(self.regular[0])
        self.sheet.save_feed_history.assert_called_once_with(["wing_nostalgia"])

    def test_caption_is_optional_even_on_a_priority_post(self):
        for value in (
            None,
            "",
            "   ",
            "Admin reply: So relatable!",
            "Chai time #jee",
            "sharing chai after the last tutorial. 😭",
        ):
            with self.subTest(caption=value):
                post = row(20, manual=True)
                self.poster.schedule_instagram_post.reset_mock()
                self.run_batch([post], {**moderation(20), "caption": value})
                self.assertEqual(post.caption, "")
                self.assertTrue(post.moderation_passed)
                self.poster.schedule_instagram_post.assert_called_once_with(post)

    def test_missing_caption_does_not_block_an_approved_batch(self):
        reviews = [moderation(c.row_num) for c in self.regular]
        del reviews[1]["caption"]
        self.run_batch(self.regular, *reviews, scores(2, 4, 1, 3, 2))
        self.assertEqual(self.regular[1].caption, "")
        self.assertEqual(self.regular[3].caption, "Tutorial 13 ended at the chai stall.")
        self.assertEqual(self.poster.schedule_instagram_post.call_count, 2)
        self.assertEqual(self.create.call_count, 6)

    def test_same_line_only_appears_once_across_priority_and_ranked_posts(self):
        priority = row(20, manual=True)
        reviews = [moderation(c.row_num) for c in self.regular]
        reviews[1]["caption"] = "The REAL tutorial starts over chai! 😂"
        self.run_batch(
            [priority, *self.regular],
            {**moderation(20), "caption": "The real tutorial starts over chai."},
            *reviews,
            scores(2, 4, 1, 3, 2),
        )
        self.assertEqual(priority.caption, "The real tutorial starts over chai.")
        self.assertEqual(self.regular[1].caption, "")
        self.assertEqual(self.poster.schedule_instagram_post.call_count, 2)
        self.assertEqual(self.create.call_count, 7)

    def test_empty_or_underfilled_regular_queue(self):
        for rows in ([], self.regular[:4]):
            with self.subTest(count=len(rows)):
                self.run_batch(rows)
                self.create.assert_not_called()
                self.assert_no_publication_or_writes()

    def test_all_unsafe_skips_ranking(self):
        reviews = [moderation(c.row_num, False) for c in self.regular]
        reviews[0]["caption"] = "A caption cannot rescue an unsafe confession."
        self.run_batch(self.regular, *reviews)
        self.assertTrue(all(not c.caption for c in self.regular))
        self.assertEqual(self.create.call_count, 5)
        self.poster.schedule_instagram_post.assert_not_called()
        self.sheet.save_feed_history.assert_not_called()
        self.poster.share_text_story.assert_not_called()
        self.poster.delete_all_assets.assert_not_called()
        self.sheet.mark_confession_as_processed.assert_has_calls(
            [call(c.row_num, 0) for c in self.regular]
        )

    def test_rejected_priority_does_not_block_later_priority_entries(self):
        rows = [row(n, manual=True) for n in range(20, 24)]
        self.run_batch(rows + self.regular, moderation(20, False), moderation(21), moderation(22))
        self.assertEqual(self.create.call_count, 3)
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list, [call(rows[1]), call(rows[2])]
        )
        self.assertEqual(
            self.sheet.mark_confession_as_processed.call_args_list,
            [call(21, 1, clear_manual_post=True), call(22, 1, clear_manual_post=True)],
        )

    def test_duplicate_across_priority_and_regular_slots_is_only_reviewed_once(self):
        priority = row(20, manual=True)
        self.regular[0].text = priority.text.upper().replace(" ", "  ")
        self.regular[1].text = self.regular[2].text
        self.run_batch(
            [priority, *self.regular],
            moderation(20),
            moderation(11),
            moderation(13),
            moderation(14),
            scores(1, 4, 3),
        )
        self.assertEqual(self.create.call_count, 5)
        self.assertEqual(
            self.poster.schedule_instagram_post.call_args_list, [call(priority), call(self.regular[3])]
        )

    def test_manual_requires_an_available_moderation_client(self):
        self.app.gemini_processor = None
        del os.environ["NVIDIA_API_KEY"]
        self.run_batch([row(20, manual=True)])
        self.assert_no_publication_or_writes()

    def test_public_rejection_story_needs_separate_approval_of_exact_text(self):
        reviews = [moderation(c.row_num, False) for c in self.regular]
        reviews[0]["story_review_reason"] = "Respect privacy."
        reviews[1]["story_review_reason"] = "Keep details anonymous."
        expected = "Respect privacy.\n\nKeep details anonymous."
        self.run_batch(self.regular, *reviews, moderation(0, False))
        self.assertEqual(self.create.call_count, 6)
        self.assertEqual(
            json.loads(self.create.call_args.kwargs["messages"][1]["content"]), {"text": expected}
        )
        self.poster.share_text_story.assert_not_called()
        self.poster.delete_all_assets.assert_not_called()
        self.run_batch(self.regular, *reviews, moderation(0))
        self.poster.share_text_story.assert_called_once()
        self.assertEqual(self.poster.share_text_story.call_args.args, (expected,))
        self.poster.schedule_instagram_post.assert_not_called()
        self.sheet.save_feed_history.assert_not_called()

    def test_publisher_checks_whole_list_before_first_post(self):
        self.regular[0].moderation_passed = True
        with self.assertRaises(RuntimeError):
            self.app.schedule_posts(self.regular[:2])
        self.assert_no_publication_or_writes()

    def test_direct_poster_call_stops_before_rendering_unapproved_text(self):
        with patch("insta_poster.ConfessionImageGenerator") as renderer:
            self.assertFalse(InstagramPoster.schedule_instagram_post(self.poster, row(1, manual=True)))
            renderer.assert_not_called()

    def test_publishing_failure_keeps_rows_pending(self):
        self.poster.schedule_instagram_post.return_value = False
        self.run_batch(
            self.regular, *(moderation(c.row_num) for c in self.regular), scores(2, 4, 1, 3, 2)
        )
        self.assertEqual(self.poster.schedule_instagram_post.call_count, 2)
        self.sheet.mark_confession_as_processed.assert_not_called()
        self.sheet.save_feed_history.assert_not_called()

    def test_manual_cannot_bypass_unavailable_moderation(self):
        self.create.side_effect = APIConnectionError(
            request=httpx.Request("POST", "https://offline.invalid"),
            message="PRIVATE-ERROR",
        )
        with self.assertRaises(RuntimeError) as error:
            self.run_batch([row(20, manual=True)])
        self.assertNotIn("PRIVATE-ERROR", str(error.exception) + self.output.getvalue())
        self.assert_no_publication_or_writes()

    def test_malformed_moderation_or_incomplete_scores_abort_mixed_batch(self):
        rows = [row(20, manual=True), *self.regular]
        reviews = [moderation(c.row_num) for c in self.regular]
        cases = {
            "moderation": [moderation(10, "false")],
            "approval_with_rejection": [{**moderation(10), "rejection_reason": "Unsafe"}],
            "approval_with_review": [{**moderation(10), "story_review_reason": "Private"}],
            "rejected_for_feed_but_shared": [{**moderation(10, False), "story_share_candidate": True}],
            "ranking": [*reviews, scores(1, 2, 3, 4)],
        }
        for stage, invalid in cases.items():
            with self.subTest(stage=stage):
                with self.assertRaises(RuntimeError) as error:
                    self.run_batch(rows, moderation(20), *invalid)
                self.assertNotIn("Entry-", str(error.exception) + self.output.getvalue())
                self.assert_no_publication_or_writes()
