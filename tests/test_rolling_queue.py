"""Run consecutive batches against the same in-memory form and queue worksheet."""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import gspread

from iitkqc.editorial.diversity import IST
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.integrations.queue_tab import QUEUE_COLUMNS, QUEUE_TAB
from iitkqc.integrations.sheets import SubmissionSheet
from iitkqc.media.renderer import MediaReviewRequired
from iitkqc.pipeline import Pipeline

RATINGS = {
    48.75: (1, 2, 3, 2, 3),
    50: (2, 2, 2, 2, 2),
    63.75: (2, 3, 3, 3, 2),
    65: (3, 2, 2, 3, 3),
    70: (3, 2, 3, 3, 3),
    75: (3, 3, 3, 3, 3),
    80: (3, 3, 4, 3, 3),
    85: (3, 4, 4, 3, 3),
    90: (4, 3, 3, 4, 4),
}
FIELDS = ("sendability", "relatability", "storytelling", "emotional_impact", "iitk_specificity")


class RollingQueueTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"NVIDIA_API_KEY": "offline"}, clear=True))
        self.logs = self.enterContext(redirect_stdout(io.StringIO()))
        self.now = datetime(2026, 12, 17, 15, tzinfo=IST)
        self.clock = self.enterContext(patch("iitkqc.pipeline.datetime"))
        self.clock.now.return_value = self.now
        self.rows = [["Timestamp", "Confession", "Status", "Post", "12", "sheet-token"]]
        self.queue = []
        auth = self.enterContext(patch("gspread.service_account"))
        self.book = auth.return_value.open_by_url.return_value
        self.book.timezone = "Asia/Kolkata"
        self.book.locale = "en_IN"
        self.book.batch_update.side_effect = self.apply
        self.book.worksheet.side_effect = gspread.WorksheetNotFound
        form = self.book.get_worksheet.return_value
        form.id = 0
        form.get_all_values.side_effect = lambda: deepcopy(self.rows)
        form.col_values.side_effect = lambda *a, **kw: [r[0] for r in self.rows]
        form.row_values.side_effect = lambda n: self.rows[n - 1].copy()
        form.batch_get.side_effect = lambda ranges: [
            [self.rows[int(r.split(":")[0]) - 1]] for r in ranges
        ]
        client = self.enterContext(patch("iitkqc.integrations.nvidia.OpenAI"))
        self.request = client.return_value.chat.completions.create
        self.request.side_effect = self.respond
        self.ratings = {}
        self.poster = Mock(publication_uncertain=False)
        self.poster.publish_confession.return_value = True

    def apply(self, batch):
        for item in batch["requests"]:
            if "addSheet" in item:
                props = item["addSheet"]["properties"]
                self.assertEqual(props["title"], QUEUE_TAB)
                tab = Mock(id=props["sheetId"], row_count=props["gridProperties"]["rowCount"])
                tab.get_all_values.side_effect = lambda **kw: deepcopy(self.queue)
                self.book.worksheet.side_effect = None
                self.book.worksheet.return_value = tab
                continue
            update = item["updateCells"]
            start = update["start"]
            is_form = start["sheetId"] == 0
            target = self.rows if is_form else self.queue
            for i, row in enumerate(update["rows"], start["rowIndex"]):
                if i == len(target):
                    target.append([""] * len(QUEUE_COLUMNS))
                for j, cell in enumerate(row["values"], start["columnIndex"]):
                    value = next(iter(cell.get("userEnteredValue", {}).values()), "")
                    target[i][j] = str(value) if is_form else value

    def respond(self, **kwargs):
        data = json.loads(kwargs["messages"][1]["content"])
        if "text" in data:
            safe = self.ratings[data["text"]] is not None
            result = dict(
                is_safe=safe,
                category="mess_disaster",
                sentiment="Positive",
                rejection_reason="" if safe else "unsafe",
                story_share_candidate=False,
                story_review_reason="",
            )
        else:
            result = {
                "scores": [
                    {
                        "id": entry["id"],
                        **dict(zip(FIELDS, RATINGS[self.ratings[entry["text"]]], strict=True)),
                    }
                    for entry in data["candidates"]
                ]
            }
        return Mock(choices=[Mock(finish_reason="stop", message=Mock(content=json.dumps(result)))])

    def submit(self, score, *, age=0, status="", manual=""):
        text = f"Sample {len(self.rows)}. I went looking for my lab partner and found the whole wing at tea."
        self.ratings[text] = score
        self.rows.append([(self.now - timedelta(hours=age)).isoformat(), text, status, manual])
        return len(self.rows)

    def batch(self, limit=2, *, success=True):
        self.request.reset_mock()
        self.poster.publish_confession.reset_mock()
        sheet = SubmissionSheet("offline", "offline.json")
        self.assertEqual(
            Pipeline(sheet, self.poster, NvidiaReviewer(), limit, False).run(), success
        )
        return [call.args[0].row_num for call in self.poster.publish_confession.call_args_list]

    def entry(self, number):
        return next(
            dict(zip(QUEUE_COLUMNS, row, strict=True)) for row in self.queue[2:] if row[0] == number
        )

    def test_carry_across_newer_statuses_without_reviving_old_rows(self):
        historical = self.submit(90)
        self.submit(70, status="1")
        runner_up = self.submit(75)
        winner = self.submit(85)
        self.assertEqual(self.batch(), [winner])
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.entry(runner_up)["state"], "ready")
        self.assertEqual(self.batch(), [runner_up])
        self.request.assert_not_called()
        self.assertEqual(self.entry(runner_up)["state"], "published")
        self.assertEqual(self.entry(runner_up)["token"], "")
        self.assertEqual(self.entry(runner_up)["attempts"], 1)
        self.assertEqual(self.rows[historical - 1][2], "")
        self.assertEqual(self.rows[0][4], "14")
        self.assertEqual(self.batch(), [])
        self.assertNotIn("my lab partner", str(self.queue) + self.logs.getvalue())

    def test_exact_cutoffs_held_rows_do_not_compete_and_manual_needs_fresh_approval(self):
        low, held, near, eligible = [self.submit(score, age=35) for score in (48.75, 50, 63.75, 65)]
        self.assertEqual(self.batch(), [eligible])
        self.assertEqual(self.rows[low - 1][2], "0")
        for number in (held, near):
            self.assertEqual(self.entry(number)["state"], "review")
            self.assertEqual(self.rows[number - 1][2], "")
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.rows[held - 1][3] = "1"
        self.assertEqual(self.batch(), [held])
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.rows[held - 1][2:], ["1", ""])

    def test_old_review_holds_cannot_block_new_submissions(self):
        for _ in range(5):
            self.submit(50)
        self.assertEqual(self.batch(), [])
        new = self.submit(75)
        self.assertEqual(self.batch(), [new])
        self.assertEqual(self.request.call_count, 2)

    def test_two_exceptional_items_in_three_and_mixed_cached_and_fresh_scores(self):
        retained = self.submit(80, age=24)
        a, b = self.submit(85), self.submit(90)
        self.assertEqual(self.batch(), [b, a])
        new = self.submit(85)
        self.assertEqual(self.batch(), [retained])
        self.assertEqual(self.entry(retained)["score"], 80)
        self.assertEqual(self.request.call_count, 2)
        sent = json.loads(self.request.call_args.kwargs["messages"][1]["content"])
        self.assertEqual(sent["candidates"], [{"id": 1, "text": self.rows[new - 1][1]}])

    def test_editing_held_and_retained_rows_requires_new_moderation(self):
        held, retained = self.submit(50), self.submit(70)
        self.submit(85)
        self.batch()
        for number in (held, retained):
            self.rows[number - 1][1] += " Changed."
            self.ratings[self.rows[number - 1][1]] = None
        self.assertEqual(self.batch(), [])
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.entry(held)["state"], "skipped")
        self.assertEqual(self.entry(retained)["state"], "skipped")

    def test_five_oldest_get_reviewed_even_with_more_waiting(self):
        for _ in range(5):
            self.submit(75)
        sixth = self.submit(90)
        self.assertEqual(len(self.batch()), 2)
        self.assertEqual(self.entry(sixth)["state"], "pending")
        self.assertEqual(self.request.call_count, 6)
        self.assertIn(sixth, self.batch())
        self.assertEqual(self.request.call_count, 2)

    def test_post_after_sheet_confirmation_failure_is_never_automatically_retried(self):
        item = self.submit(85)
        with (
            patch.object(SubmissionSheet, "record_post", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            self.batch()
        self.assertEqual(self.entry(item)["state"], "publishing")
        with self.assertRaisesRegex(RuntimeError, "read submissions"):
            self.batch()
        self.request.assert_not_called()

    def test_timeout_on_publish_requires_reconciliation(self):
        item = self.submit(85)
        self.poster.publish_confession.return_value = False
        self.poster.publication_uncertain = True
        with self.assertRaisesRegex(RuntimeError, "unknown"):
            self.batch()
        self.assertEqual(self.entry(item)["state"], "uncertain")
        with self.assertRaisesRegex(RuntimeError, "read submissions"):
            self.batch()
        self.request.assert_not_called()

    def test_retry_after_prepublication_failure_reuses_approval(self):
        first = self.submit(90)
        self.submit(85)
        self.submit(70)
        self.submit(70)
        self.poster.publish_confession.side_effect = [False, True]
        sheet = SubmissionSheet("offline", "offline.json")
        self.assertFalse(Pipeline(sheet, self.poster, NvidiaReviewer(), diversity=False).run())
        self.assertEqual(self.entry(first)["state"], "retry")
        self.poster.publish_confession.side_effect = None
        self.assertEqual(self.batch(), [first])
        self.request.assert_not_called()
        self.assertEqual(self.entry(first)["attempts"], 2)

    def test_unrenderable_posts_stop_competing_and_newer_posts_move_forward(self):
        oversized = [self.submit(score) for score in (90, 85)]
        valid = [self.submit(75) for _ in range(4)]
        self.poster.publish_confession.side_effect = [MediaReviewRequired, MediaReviewRequired]
        self.assertEqual(self.batch(success=False), oversized)
        for number in oversized:
            self.assertEqual(self.entry(number)["state"], "review")
            self.assertEqual(self.rows[number - 1][2], "")
        self.poster.publish_confession.side_effect = None
        self.assertEqual(len(self.batch()), 2)
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.entry(valid[-1])["state"], "published")
        self.batch()
        self.batch()
        self.assertTrue(all(self.entry(number)["state"] == "published" for number in valid))

    def test_three_confirmed_failures_allow_other_entries_to_progress(self):
        failing = [self.submit(score) for score in (90, 85)]
        others = [self.submit(75) for _ in range(4)]
        self.poster.publish_confession.side_effect = lambda post: post.row_num not in failing
        for attempt in range(1, 4):
            self.assertEqual(self.batch(success=False), failing)
            for number in failing:
                self.assertEqual(self.entry(number)["attempts"], attempt)
                self.assertEqual(self.entry(number)["state"], "review" if attempt == 3 else "retry")
            if attempt > 1:
                self.request.assert_not_called()
        self.assertEqual(len(self.batch()), 2)
        self.assertEqual(self.entry(others[-1])["state"], "published")

    def test_editing_a_failed_submission_starts_a_new_review_and_attempt_count(self):
        item = self.submit(85)
        self.poster.publish_confession.return_value = False
        for _ in range(3):
            self.batch(success=False)
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.rows[item - 1][1] += " Revised ending."
        self.ratings[self.rows[item - 1][1]] = 85
        self.assertEqual(self.batch(success=False), [item])
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.entry(item)["attempts"], 1)
        self.assertEqual(self.entry(item)["state"], "retry")

    def test_uncertain_outcome_blocks_other_posts_until_count_is_reconciled(self):
        item = self.submit(85)
        self.poster.publish_confession.return_value = False
        self.poster.publication_uncertain = True
        with self.assertRaises(RuntimeError):
            self.batch()
        next_item = self.submit(90)
        with self.assertRaises(RuntimeError):
            self.batch()
        self.poster.publish_confession.assert_not_called()
        self.rows[item - 1][2] = "1"
        self.rows[0][4] = "13"
        self.poster.publish_confession.return_value = True
        self.poster.publication_uncertain = False
        self.assertEqual(self.batch(), [next_item])
        self.assertEqual(self.poster.publish_confession.call_args.args[0].count, 14)
