"""Offline checks for the editorial rules and the bounded Google Sheets record."""

import unittest
from datetime import UTC, datetime
from itertools import combinations_with_replacement, product
from unittest.mock import Mock, patch

import gspread

from iitkqc.editorial.diversity import IST, RankedPost, choose_next, matches_slot, time_slot
from iitkqc.integrations.sheets import HISTORY_MARKER, HISTORY_TAB, SubmissionSheet
from iitkqc.models import Confession, ConfessionScore


def entry(topic, ratings=(3, 3, 3, 3, 3), angle="other", index=1):
    post = Confession("time", index, "private", category=topic, angle=angle, moderation_passed=True)
    send, relate, story, emotion, campus = ratings
    score = ConfessionScore(
        id=index,
        sendability=send,
        relatability=relate,
        storytelling=story,
        emotional_impact=emotion,
        iitk_specificity=campus,
    )
    return RankedPost(post, score)


class DiversityTests(unittest.TestCase):
    def test_every_reachable_score_pair_respects_quality_and_adjacency(self):
        ratings = {}
        for vector in product(range(5), repeat=5):
            total = entry("secret_crush", vector).score.weighted_score
            if total > 0:
                ratings[total] = vector
        for low, high in combinations_with_replacement(sorted(ratings), 2):
            leader = entry("secret_crush", ratings[high])
            alternative = entry("mess_disaster", ratings[low], index=2)
            close = low == high or (low >= 75 and high - low <= 5)
            for slot in ("morning", "lunch", "evening", "off"):
                for previous in ("secret_crush", "mess_disaster"):
                    history = [previous, "mess_disaster", "secret_crush"]
                    actual = choose_next([leader, alternative], history, slot)
                    expected = alternative if close and previous == "secret_crush" else leader
                    self.assertIs(actual, expected, (low, high, slot, previous))

    def test_debate_cannot_jump_the_gap_repeat_the_last_topic_or_win_on_bait(self):
        debate = entry("mess_disaster", angle="debate")
        stronger = entry("wing_nostalgia", (4, 3, 3, 3, 3))
        self.assertIs(choose_next([stronger, debate], [], "lunch"), stronger)
        strong = entry("wing_nostalgia", (3, 3, 4, 3, 3))
        self.assertIs(choose_next([strong, debate], ["mess_disaster"], "off"), strong)
        weak_send = entry("mess_disaster", (2, 4, 4, 3, 3), "debate")
        self.assertIs(choose_next([strong, weak_send], [], "off"), strong)

    def test_slot_boundaries_use_ist_even_for_a_utc_runner(self):
        for hour, minute, expected in (
            (8, 59, "off"),
            (9, 0, "morning"),
            (11, 59, "morning"),
            (12, 0, "lunch"),
            (15, 59, "lunch"),
            (16, 0, "evening"),
            (20, 59, "evening"),
            (21, 0, "off"),
        ):
            now = datetime(2026, 12, 19, hour, minute, tzinfo=IST).astimezone(UTC)
            with self.subTest(now=now):
                self.assertEqual(time_slot(now), expected)

    def test_weak_batch_only_reorders_exact_ties(self):
        leader = entry("crush", (3, 2, 3, 4, 3))
        close = entry("mess rant", (3, 3, 3, 3, 2))
        tied = entry("mess rant", (3, 2, 3, 4, 3))
        for alternative, expected in [(close, leader), (tied, tied)]:
            self.assertIs(choose_next([leader, alternative], ["secret_crush"], "lunch"), expected)

    def test_gap_and_floor_are_inclusive_and_cannot_drift(self):
        leader = entry("crush", (3, 3, 4, 3, 3))
        at_floor = entry("mess rant")
        below = entry("wing_nostalgia", (3, 2, 3, 4, 3))
        self.assertIs(choose_next([leader, at_floor], ["secret_crush"], "evening"), at_floor)
        self.assertIs(choose_next([at_floor, below], ["mess_disaster"], "evening"), at_floor)
        top = entry("crush", (3, 4, 4, 3, 3))
        outside = entry("mess rant", (3, 3, 3, 4, 3))
        self.assertIs(choose_next([top, leader, outside], ["secret_crush"], "lunch"), top)

    def test_old_matches_decay_and_never_stack(self):
        top = entry("crush", (3, 3, 3, 3, 4))
        fresh = entry("mess rant")
        for age, winner in ((1, fresh), (2, top), (3, top)):
            recent = ["campus_life"] * age + ["secret_crush"]
            self.assertIs(choose_next([top, fresh], recent, "off"), winner)
        recent = ["campus_life", "secret_crush", "secret_crush"]
        self.assertIs(choose_next([top, fresh], recent, "evening"), top)

    def test_slot_can_only_move_one_score_step_when_equally_fresh(self):
        target = entry("mess_disaster")
        for ratings, match_wins in [((3, 3, 3, 4, 2), True), ((3, 3, 3, 3, 4), False)]:
            leader = entry("wing_nostalgia", ratings)
            expected = target if match_wins else leader
            self.assertIs(choose_next([leader, target], [], "lunch"), expected)
            self.assertIs(choose_next([leader, target], [], "off"), leader)

    def test_all_three_preferences_and_fallback_order(self):
        same = (4, 2, 3, 3, 3)
        funny = entry("campus_life", same, "humour")
        lunch = entry("mess rant", same)
        story = entry("secret_crush", same)
        ranked = [lunch, story, funny]
        for slot, expected in (
            ("morning", funny),
            ("lunch", lunch),
            ("evening", story),
            ("off", lunch),
        ):
            self.assertIs(choose_next(ranked, [], slot), expected)
        self.assertTrue(matches_slot(entry("campus_life"), "morning"))
        self.assertTrue(matches_slot(entry("fest_energy", angle="discussion"), "lunch"))
        self.assertTrue(matches_slot(entry("campus_life", angle="heartfelt"), "evening"))
        self.assertTrue(matches_slot(entry("fest_energy", (2, 3, 4, 2, 2)), "evening"))
        self.assertFalse(matches_slot(entry("campus_life", same, "unknown"), "morning"))

    def test_no_novelty_never_blocks_a_post_or_changes_a_complete_tie(self):
        ranked = [entry("secret_crush", index=i) for i in (2, 1)]
        self.assertIs(choose_next(ranked, ["secret_crush"] * 3, "evening"), ranked[0])


class HistorySheetTests(unittest.TestCase):
    def setUp(self):
        self.reader = SubmissionSheet.__new__(SubmissionSheet)
        self.reader.client = Mock()
        self.reader.sheet_url = "offline"
        self.book = self.reader.client.open_by_url.return_value
        self.tab = self.book.worksheet.return_value

    def assert_update(self, update, sheet_id, topics):
        self.assertEqual(update["start"], {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": 0})
        self.assertEqual(update["fields"], "userEnteredValue")
        expected = [{"userEnteredValue": {"stringValue": key}} for key in [HISTORY_MARKER, *topics]]
        self.assertEqual(update["rows"], [{"values": expected}])

    def test_create_and_initialize_atomically_on_first_success(self):
        self.book.worksheet.side_effect = gspread.WorksheetNotFound(HISTORY_TAB)
        self.assertEqual(self.reader.load_feed_history(), [])
        self.book.batch_update.assert_not_called()
        self.reader.save_feed_history(["campus_life"])
        self.reader.save_feed_history(["mess_disaster", "campus_life"])
        first, second = self.book.batch_update.call_args_list
        create, write = first.args[0]["requests"]
        properties = create["addSheet"]["properties"]
        self.assertEqual(properties["title"], HISTORY_TAB)
        self.assertEqual(properties["gridProperties"], {"rowCount": 1, "columnCount": 4})
        tab_id = properties["sheetId"]
        self.assert_update(write["updateCells"], tab_id, ["campus_life"])
        [write] = second.args[0]["requests"]
        self.assert_update(write["updateCells"], tab_id, ["mess_disaster", "campus_life"])
        self.book.get_worksheet.assert_not_called()

    def test_failed_initialization_does_not_assume_the_tab_exists(self):
        self.book.worksheet.side_effect = gspread.WorksheetNotFound(HISTORY_TAB)
        self.reader.load_feed_history()
        self.book.batch_update.side_effect = [RuntimeError("offline"), None]
        with self.assertRaises(RuntimeError):
            self.reader.save_feed_history(["mess_disaster"])
        self.reader.save_feed_history(["campus_life", "mess_disaster"])
        self.assertIn("addSheet", self.book.batch_update.call_args.args[0]["requests"][0])

    def test_read_newest_first_and_reject_untrusted_writes(self):
        topics = ["mess_disaster", "secret_crush", "wing_nostalgia"]
        self.tab.id = 1234
        self.tab.row_values.return_value = [HISTORY_MARKER, *topics]
        self.assertEqual(self.reader.load_feed_history(), topics)
        self.book.worksheet.assert_called_once_with(HISTORY_TAB)
        for values in ([], ["private text"], topics * 2):
            with self.assertRaises(ValueError):
                self.reader.save_feed_history(values)
        self.book.batch_update.assert_not_called()
        self.reader.save_feed_history(topics)
        [write] = self.book.batch_update.call_args.args[0]["requests"]
        self.assert_update(write["updateCells"], 1234, topics)

    def test_never_overwrite_unrelated_or_malformed_state(self):
        for row in (
            [],
            ["other"],
            [HISTORY_MARKER, "=formula"],
            [HISTORY_MARKER, *(["campus_life"] * 4)],
        ):
            with self.subTest(row=row):
                self.tab.row_values.return_value = row
                with patch("builtins.print"):
                    self.assertIsNone(self.reader.load_feed_history())
                with self.assertRaises(RuntimeError):
                    self.reader.save_feed_history(["campus_life"])
        self.book.batch_update.assert_not_called()
