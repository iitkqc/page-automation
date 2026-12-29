import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import requests

from iitkqc.editorial.cadence import decide_cadence
from iitkqc.editorial.diversity import IST
from iitkqc.integrations.instagram import INSTAGRAM_API_BASE, REQUEST_TIMEOUT, InstagramPoster

NOW = datetime(2026, 12, 23, 19, tzinfo=IST)


class CadenceTests(unittest.TestCase):
    def test_daytime_boundaries_and_confirmed_empty_feed(self):
        for hour, minute, allowed in (
            (8, 59, False),
            (9, 0, True),
            (20, 59, True),
            (21, 0, True),
            (23, 44, True),
            (23, 45, False),
        ):
            with self.subTest(hour=hour, minute=minute):
                now = NOW.replace(hour=hour, minute=minute).astimezone(UTC)
                result = decide_cadence(now, [])
                self.assertEqual(result.can_publish, allowed)
                self.assertEqual(result.reason, "eligible" if allowed else "outside_daytime")
                self.assertFalse(result.drought)
                self.assertIsNone(result.last_published_at)

    def test_night_window_uses_ist_and_expires_on_the_original_date(self):
        now = NOW.replace(hour=21)
        night = decide_cadence(now.astimezone(UTC), [])
        self.assertEqual(night.night_date, now.date())
        self.assertTrue(night.window_open(now))
        self.assertFalse(night.window_open(now + timedelta(days=1)))
        self.assertFalse(night.window_open(now.replace(hour=23, minute=45)))
        self.assertFalse(decide_cadence(NOW, []).window_open(now))
        self.assertFalse(decide_cadence(now, [NOW + timedelta(minutes=1)]).can_publish)
        self.assertFalse(decide_cadence(now, [NOW] * 3).can_publish)

    def test_daily_cap_uses_ist_dates_and_counts_posts_with_identical_timestamps(self):
        now = NOW
        earlier = datetime(2026, 12, 22, 20, tzinfo=UTC)
        previous_day = datetime(2026, 12, 22, 18, tzinfo=UTC)
        latest = now - timedelta(hours=3)
        result = decide_cadence(now, [latest, previous_day, earlier, earlier])
        self.assertEqual(result.posts_today, 3)
        self.assertEqual(result.last_published_at, latest)
        self.assertFalse(result.can_publish)
        self.assertEqual(result.reason, "daily_cap")
        self.assertTrue(decide_cadence(now, [latest, previous_day, earlier]).can_publish)

    def test_holds_the_second_and_third_posts_for_their_slots(self):
        feed = [NOW.replace(hour=9)]
        self.assertEqual(decide_cadence(NOW.replace(hour=12), feed).reason, "waiting_for_slot")
        self.assertTrue(decide_cadence(NOW.replace(hour=13), feed).can_publish)
        feed.append(NOW.replace(hour=13))
        self.assertEqual(decide_cadence(NOW.replace(hour=17), feed).reason, "waiting_for_slot")
        self.assertTrue(decide_cadence(NOW.replace(hour=18), feed).can_publish)

    def test_spacing_uses_latest_instant_at_the_exact_boundary(self):
        older = NOW - timedelta(days=1)
        boundary = (NOW - timedelta(hours=2)).astimezone(UTC)
        waiting = decide_cadence(NOW, [boundary + timedelta(seconds=1), older])
        self.assertEqual(waiting.reason, "minimum_spacing")
        self.assertFalse(waiting.can_publish)
        self.assertTrue(decide_cadence(NOW, [boundary, older]).can_publish)

    def test_drought_uses_elapsed_hours_including_off_hours(self):
        now = NOW.replace(hour=2)
        boundary = now - timedelta(hours=72)
        self.assertFalse(decide_cadence(now, [boundary + timedelta(seconds=1)]).drought)
        result = decide_cadence(now, [boundary])
        self.assertTrue(result.drought)
        self.assertFalse(result.can_publish)

    def test_bad_clock_or_history_fails_closed(self):
        with self.assertRaises(ValueError):
            decide_cadence(NOW.replace(tzinfo=None), [])
        for invalid in (NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decide_cadence(NOW, [invalid])


class InstagramFeedHistoryTests(unittest.TestCase):
    def setUp(self):
        self.poster = InstagramPoster()
        self.poster.access_token = "private-token"
        self.get = self.enterContext(patch("iitkqc.integrations.instagram.requests.get"))
        self.response = self.get.return_value

    def test_reads_feed_and_reels_with_a_bearer_and_ignores_stories(self):
        self.poster.last_feed_media_id = "existing"
        self.poster.publication_uncertain = True
        self.response.json.return_value = {
            "data": [
                {"media_product_type": "FEED", "timestamp": "2026-12-23T13:30:00+0000"},
                {"media_product_type": "STORY", "timestamp": "ignored"},
                {"media_product_type": "REELS", "timestamp": "2026-12-22T13:30:00Z"},
            ]
        }
        self.assertEqual(self.poster.recent_feed_times(), [NOW, NOW - timedelta(days=1)])
        self.get.assert_called_once_with(
            f"{INSTAGRAM_API_BASE}/me/media",
            headers={"Authorization": "Bearer private-token"},
            params={"fields": "timestamp,media_product_type", "limit": 12},
            timeout=REQUEST_TIMEOUT,
        )
        self.assertEqual(self.poster.last_feed_media_id, "existing")
        self.assertTrue(self.poster.publication_uncertain)

    def test_valid_empty_media_is_allowed_but_missing_token_does_not_call_api(self):
        self.response.json.return_value = {"data": []}
        self.assertEqual(self.poster.recent_feed_times(), [])
        self.get.reset_mock()
        self.poster.access_token = ""
        with self.assertRaises(RuntimeError):
            self.poster.recent_feed_times()
        self.get.assert_not_called()

    def test_rejects_incomplete_or_malformed_feed_history(self):
        valid = {"media_product_type": "REELS", "timestamp": "2026-12-23T13:30:00Z"}
        for payload in (
            [],
            {"error": "private-token", "data": []},
            {"data": [valid, None]},
            {"data": [valid, {"timestamp": "2026-12-23T13:30:00Z"}]},
            {"data": [valid, {"media_product_type": "FEED"}]},
            {"data": [valid, {"media_product_type": "FEED", "timestamp": "2026-12-23T13:30"}]},
            {"data": [valid, {"media_product_type": "FEED", "timestamp": "private-token"}]},
        ):
            with self.subTest(payload=payload):
                self.response.json.return_value = payload
                with self.assertRaisesRegex(RuntimeError, "Instagram feed history is unavailable"):
                    self.poster.recent_feed_times()

    def test_http_or_json_errors_do_not_enclose_private_response_content(self):
        self.response.raise_for_status.side_effect = requests.HTTPError("private-token")
        with self.assertRaises(RuntimeError) as exc:
            self.poster.recent_feed_times()
        self.assertNotIn("private-token", str(exc.exception))
        self.assertTrue(exc.exception.__suppress_context__)

        self.response.raise_for_status.side_effect = None
        self.response.json.side_effect = ValueError("private-token")
        with self.assertRaises(RuntimeError) as exc:
            self.poster.recent_feed_times()
        self.assertNotIn("private-token", str(exc.exception))
