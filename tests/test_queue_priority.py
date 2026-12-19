import unittest
from datetime import UTC, datetime, timedelta

from iitkqc.editorial.diversity import (
    IST,
    RankedPost,
    choose_next,
    close_contenders,
    prioritize,
    regular_limit,
)
from iitkqc.models import Confession, ConfessionScore

NOW = datetime(2026, 12, 19, 12, tzinfo=IST)


def entry(row, ratings=(3, 3, 3, 3, 3), topic="secret_crush"):
    post = Confession("time", row, "sample", category=topic, moderation_passed=True)
    send, relate, story, emotion, campus = ratings
    score = ConfessionScore(
        id=row - 10,
        sendability=send,
        relatability=relate,
        storytelling=story,
        emotional_impact=emotion,
        iitk_specificity=campus,
    )
    return RankedPost(post, score)


class QueuePriorityTests(unittest.TestCase):
    def test_elapsed_time_boundaries_and_raw_score_are_independent(self):
        item = entry(11)
        tick = timedelta(microseconds=1)
        for hours, before, at in ((6, 0, 3), (12, 3, 6), (24, 6, 10)):
            boundary = NOW.astimezone(UTC) - timedelta(hours=hours)
            for submitted, bonus in ((boundary + tick, before), (boundary, at)):
                with self.subTest(submitted=submitted):
                    [result] = prioritize([item], {11: submitted}, NOW)
                    self.assertEqual(result.age_bonus, bonus)
                    self.assertEqual(result.priority_score, 75 + bonus)
                    self.assertIs(result.score, item.score)
                    self.assertEqual(result.score.weighted_score, 75)
                    self.assertEqual(item.age_bonus, 0)

    def test_priority_is_recomputed_without_stale_or_unreliable_age(self):
        aged = prioritize([entry(11)], {11: NOW - timedelta(days=7)}, NOW)
        self.assertEqual(aged[0].age_bonus, 10)
        for dates in ({}, {11: NOW + timedelta(days=1)}, {11: datetime(2020, 1, 1)}):
            with self.subTest(dates=dates):
                self.assertEqual(prioritize(aged, dates, NOW)[0].age_bonus, 0)

    def test_ties_use_quality_then_sendability_then_oldest(self):
        batch = [
            entry(11, (3, 4, 4, 3, 3)),
            entry(12, (3, 4, 3, 3, 3)),
            entry(13, (4, 2, 3, 2, 3)),
            entry(14),
            entry(15),
        ]
        ages = {11: 1, 12: 12, 13: 24, 14: 25, 15: 26}
        dates = {row: NOW - timedelta(hours=hours) for row, hours in ages.items()}
        ranked = prioritize(batch, dates, NOW)
        self.assertEqual([item.priority_score for item in ranked], [86, 85, 85, 85, 85])
        self.assertEqual([item.post.row_num for item in ranked], [12, 11, 13, 15, 14])
        self.assertIs(choose_next(ranked, [], "off"), ranked[0])

    def test_strong_window_counts_the_gap_from_the_highest_priority(self):
        leader = entry(11, (4, 3, 3, 4, 4))
        at_gap = entry(12, topic="mess_disaster")
        outside = entry(13, (3, 3, 3, 3, 4), "mess_disaster")
        dates = {12: NOW - timedelta(days=1), 13: NOW - timedelta(hours=12)}
        ranked = prioritize([leader, at_gap, outside], dates, NOW)
        self.assertEqual([item.priority_score for item in ranked], [90, 85, 83.5])
        self.assertEqual(close_contenders(ranked), ranked[:2])
        self.assertIs(choose_next(ranked, ["secret_crush"], "off"), ranked[1])

    def test_priority_tie_cannot_promote_a_weak_post_into_the_strong_pool(self):
        leader = entry(11, (3, 4, 3, 3, 3))
        below_floor = entry(12, (3, 2, 3, 3, 3), "mess_disaster")
        ranked = prioritize([leader, below_floor], {12: NOW - timedelta(days=1)}, NOW)
        self.assertEqual([item.priority_score for item in ranked], [80, 80])
        self.assertEqual(close_contenders(ranked), ranked[:1])

    def test_age_can_lead_a_weak_batch_without_widening_its_window(self):
        older = entry(11, (3, 2, 3, 3, 3))
        newer = entry(12, (3, 3, 3, 3, 4), "mess_disaster")
        ranked = prioritize([newer, older], {11: NOW - timedelta(days=1)}, NOW)
        self.assertIs(choose_next(ranked, ["secret_crush"], "lunch").post, older.post)

    def test_attempt_caps_use_distinct_batch_size_and_raw_exceptional_scores(self):
        exceptional = [entry(row, (3, 4, 4, 3, 3)) for row in (11, 12)]
        ordinary = [entry(row) for row in (13, 14, 15)]
        for size, limit in enumerate((0, 1, 1, 1, 2, 2)):
            with self.subTest(size=size):
                self.assertEqual(regular_limit(size, (ordinary + exceptional)[:size]), limit)
        self.assertEqual(regular_limit(2, exceptional), 1)
        self.assertEqual(regular_limit(3, exceptional), 2)
        self.assertEqual(regular_limit(5, []), 0)
        self.assertEqual(regular_limit(5, ordinary[:1]), 1)
        almost = entry(13, (4, 3, 3, 3, 3))
        ranked = prioritize([exceptional[0], almost], {13: NOW - timedelta(days=1)}, NOW)
        self.assertEqual(regular_limit(3, ranked), 1)
