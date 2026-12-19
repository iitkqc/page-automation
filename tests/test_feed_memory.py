"""The optional remote topic backup must never become a publication gate."""

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

import requests

from feed_memory import BASE, PREFIX, SCOPE, FeedMemory
from main import ConfessionAutomation
from model import Confession

TOPICS = ["mess_disaster", "campus_life"]
SNAPSHOT = {
    "id": "4c87a2a3-ef1c-4c78-acd8-8ec22a29dfa2",
    "user_id": SCOPE,
    "memory": PREFIX + ", ".join(TOPICS),
}


def response(records, status=200):
    result = Mock(status_code=status)
    result.json.return_value = {"count": len(records), "results": records}
    return result


class FeedMemoryTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.request = self.enterContext(patch("feed_memory.requests.request"))
        self.enterContext(patch.dict(os.environ, {"MEM0_API_KEY": "test-only"}, clear=True))
        self.app = ConfessionAutomation()
        self.app.google_reader = Mock()
        self.app.google_reader.get_count.return_value = 10
        self.app.instagram_poster = Mock()
        self.app.instagram_poster.schedule_instagram_post.return_value = True
        self.posts = [
            Confession(
                "private-time",
                i,
                "private confession",
                category=category,
                moderation_passed=True,
                force_post=True,
            )
            for i, category in enumerate(("secret_crush", "wing_nostalgia"), 1)
        ]

    def test_missing_key_or_disabled_feature_never_calls_mem0(self):
        memory = FeedMemory(None)
        self.assertEqual(memory.load(), [])
        memory.save(TOPICS)
        self.app.feed_diversity = False
        self.assertEqual(self.app.schedule_posts(self.posts)[1], {1, 2})
        self.request.assert_not_called()

    def test_first_backup_uses_only_final_categories_and_disables_inference(self):
        self.app.google_reader.load_feed_history.return_value = TOPICS
        self.request.side_effect = [response([]), response([])]
        self.app.schedule_posts(self.posts)
        read, write = self.request.call_args_list
        self.assertEqual(read.kwargs["json"], {"filters": {"user_id": SCOPE}})
        self.assertEqual(write.args, ("POST", BASE + "/v3/memories/add/"))
        self.assertEqual(
            write.kwargs["json"],
            {
                "user_id": SCOPE,
                "infer": False,
                "messages": [
                    {
                        "role": "user",
                        "content": PREFIX + "wing_nostalgia, secret_crush, mess_disaster",
                    }
                ],
            },
        )
        for operation in (read, write):
            self.assertFalse(operation.kwargs["allow_redirects"])
            self.assertEqual(operation.kwargs["timeout"], (2, 3))
            self.assertNotIn("private", str(operation.kwargs["json"]))

    def test_missing_sheet_recovers_snapshot_and_replaces_same_record_once(self):
        self.app.google_reader.load_feed_history.return_value = []
        self.request.side_effect = [response([SNAPSHOT]), response([])]
        self.app.schedule_posts(self.posts)
        self.assertEqual(
            self.app.google_reader.save_feed_history.call_args_list[0].args[0],
            ["secret_crush", *TOPICS],
        )
        _read, write = self.request.call_args_list
        self.assertEqual(write.args, ("PUT", BASE + "/v1/memories/" + SNAPSHOT["id"] + "/"))
        self.assertEqual(
            write.kwargs["json"]["text"], PREFIX + "wing_nostalgia, secret_crush, mess_disaster"
        )

    def test_bad_or_unrelated_records_are_never_used_or_overwritten(self):
        for records in (
            [SNAPSHOT, SNAPSHOT],
            [{**SNAPSHOT, "user_id": "personal"}],
            [{**SNAPSHOT, "id": "../invalid"}],
            [{**SNAPSHOT, "memory": "Private"}],
            [{**SNAPSHOT, "memory": PREFIX + "unknown"}],
        ):
            with self.subTest(records=records):
                self.request.reset_mock()
                self.request.return_value = response(records)
                memory = FeedMemory("test-only")
                self.assertEqual(memory.load(), [])
                memory.save(TOPICS)
                self.request.assert_called_once()

    def test_quota_auth_and_network_failures_leave_in_run_selection_intact(self):
        self.app.google_reader.load_feed_history.return_value = None
        for failure in (
            requests.Timeout("test-only"),
            requests.ConnectionError("test-only"),
            *(response([], code) for code in (301, 401, 402, 403, 429, 503)),
        ):
            with self.subTest(failure=failure):
                self.request.reset_mock()
                self.request.side_effect = [failure]
                self.assertEqual(self.app.schedule_posts(self.posts), ({1, 2}, {1, 2}))
                self.request.assert_called_once()
                self.app.google_reader.save_feed_history.assert_not_called()
                self.assertNotIn("test-only", self.output.getvalue())

    def test_backup_failure_does_not_retry_or_undo_success(self):
        self.app.google_reader.load_feed_history.return_value = TOPICS
        self.request.side_effect = [response([SNAPSHOT]), response([], 429)]
        self.assertEqual(self.app.schedule_posts(self.posts), ({1, 2}, {1, 2}))
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.app.google_reader.increment_count.call_count, 2)
        self.assertEqual(self.app.google_reader.save_feed_history.call_count, 2)
        self.assertEqual(self.app.instagram_poster.schedule_instagram_post.call_count, 2)

    def test_failed_publication_never_writes_any_history(self):
        self.app.google_reader.load_feed_history.return_value = []
        self.request.return_value = response([SNAPSHOT])
        self.app.instagram_poster.schedule_instagram_post.return_value = False
        self.assertEqual(self.app.schedule_posts(self.posts)[1], set())
        self.request.assert_called_once()
        self.app.google_reader.save_feed_history.assert_not_called()
