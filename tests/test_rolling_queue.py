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

from iitkqc.editorial.cadence import decide_cadence
from iitkqc.editorial.diversity import IST
from iitkqc.editorial.duplicates import content_key
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.integrations.queue_tab import QUEUE_COLUMNS, QUEUE_MARKER, QUEUE_TAB, ROW_NUMBER_COLUMNS
from iitkqc.integrations.reserve import RESERVE_HEADERS, RESERVE_TAB
from iitkqc.integrations.sheets import SubmissionSheet
from iitkqc.media.renderer import MediaReviewRequired
from iitkqc.pipeline import Pipeline

RATINGS = {
    0: (0, 0, 0, 0, 0),
    41.25: (2, 2, 1, 1, 2),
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
        self.book.worksheets.return_value = []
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
                tab = Mock(
                    id=props["sheetId"],
                    row_count=props["gridProperties"]["rowCount"],
                    col_count=props["gridProperties"]["columnCount"],
                )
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
                    if j == len(target[i]):
                        target[i].append("")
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
        stamp = self.now - timedelta(hours=age) + timedelta(seconds=len(self.rows))
        self.rows.append([stamp.isoformat(), text, status, manual])
        return len(self.rows)

    def batch(self, limit=2, *, success=True, cadence=None):
        self.request.reset_mock()
        self.poster.publish_confession.reset_mock()
        sheet = SubmissionSheet("offline", "offline.json")
        self.assertEqual(
            Pipeline(sheet, self.poster, NvidiaReviewer(), limit, False, cadence=cadence).run(),
            success,
        )
        return [call.args[0].row_num for call in self.poster.publish_confession.call_args_list]

    def entry(self, number):
        return next(
            dict(zip(QUEUE_COLUMNS, row, strict=True))
            for row in reversed(self.queue[2:])
            if row[0] == number
        )

    def night(self, feed=()):
        now = self.now.replace(hour=21, minute=13)
        self.clock.now.return_value = now
        self.poster.recent_feed_times.return_value = list(feed)
        return decide_cadence(now, feed)

    def test_night_selects_best_today_across_batches_before_stronger_backlog(self):
        backlog = self.submit(90, age=24)
        self.submit(80, age=12)
        for _ in range(4):
            self.submit(50)
        winner = self.submit(85)
        self.submit(None)
        self.assertEqual(self.batch(cadence=self.night()), [winner])
        self.assertEqual(self.entry(backlog)["state"], "pending")
        self.assertEqual(self.entry(winner)["state"], "published")
        self.assertEqual(self.request.call_count, 9)

    def test_daytime_holds_low_scores_for_night_and_rechecks_winner_only(self):
        runner_up = self.submit(41.25, age=2)
        winner = self.submit(48.75, age=1)
        unsafe = self.submit(None)
        zero = self.submit(0)
        with patch.object(SubmissionSheet, "stage_reserve", return_value=False):
            self.assertEqual(self.batch(cadence=decide_cadence(self.now, [])), [])
        self.assertEqual(self.entry(winner)["decision"], "nightly_hold")
        self.assertEqual(self.rows[winner - 1][2], "")
        self.assertEqual(self.entry(unsafe)["state"], "skipped")
        self.assertEqual(self.entry(zero)["state"], "skipped")
        self.assertEqual(self.batch(cadence=self.night()), [winner])
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.entry(runner_up)["decision"], "nightly_hold")
        self.clock.now.return_value = self.now + timedelta(days=1)
        with patch.object(SubmissionSheet, "stage_reserve", return_value=False):
            self.assertEqual(
                self.batch(cadence=decide_cadence(self.clock.now.return_value, [])), []
            )
        self.assertEqual(self.entry(runner_up)["state"], "skipped")
        self.request.assert_not_called()

    def test_second_safety_rejection_moves_to_next_today_and_stays_skipped(self):
        rejected = self.submit(48.75, age=1)
        approved = self.submit(41.25, age=1)
        with patch.object(SubmissionSheet, "stage_reserve", return_value=False):
            self.assertEqual(self.batch(cadence=decide_cadence(self.now, [])), [])
        self.ratings[self.rows[rejected - 1][1]] = None
        self.assertEqual(self.batch(cadence=self.night()), [approved])
        self.assertEqual(self.entry(rejected)["state"], "skipped")
        self.assertEqual(self.entry(rejected)["token"], "")
        self.assertEqual(self.entry(rejected)["decision"], "unsafe")

    def test_expired_nightly_holds_leave_all_daytime_slots_available(self):
        held = [self.submit(41.25, age=1) for _ in range(5)]
        with patch.object(SubmissionSheet, "stage_reserve", return_value=False):
            self.assertEqual(self.batch(cadence=decide_cadence(self.now, [])), [])
        self.now += timedelta(days=1)
        self.clock.now.return_value = self.now
        winner = self.submit(85)
        self.assertEqual(self.batch(cadence=decide_cadence(self.now, [])), [winner])
        self.assertEqual(self.request.call_count, 2)
        for number in held:
            self.assertEqual(self.entry(number)["state"], "skipped")

    def test_night_does_not_reopen_old_skips_duplicates_or_operational_holds(self):
        self.submit(85, status="0")
        old = self.submit(85, status="1")
        copy = self.submit(80)
        self.rows[copy - 1][1] = self.rows[old - 1][1]
        held = self.submit(75)
        self.poster.publish_confession.side_effect = MediaReviewRequired
        self.assertEqual(self.batch(success=False), [held])
        self.poster.publish_confession.side_effect = None
        with patch.object(SubmissionSheet, "stage_reserve", return_value=False):
            self.assertEqual(self.batch(cadence=self.night()), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(held)["decision"], "media_review")
        self.assertEqual(self.entry(copy)["decision"], "duplicate")

    def test_night_stops_on_archived_receipt_even_if_instagram_lags(self):
        first = self.submit(85)
        self.assertEqual(self.batch(), [first])
        receipt = self.queue[2]
        receipt[QUEUE_COLUMNS.index("published_at")] = self.now.isoformat()
        self.rows.pop()
        self.submit(90)
        self.rows[-1][1] += " Different submission."
        with patch.object(SubmissionSheet, "stage_reserve") as stage:
            self.assertEqual(self.batch(cadence=self.night()), [])
        self.request.assert_not_called()
        stage.assert_not_called()

    def test_night_can_follow_a_non_confession_post_but_holds_on_feed_change(self):
        winner = self.submit(75)
        night = self.night([self.now])
        self.poster.recent_feed_times.return_value = [self.now.replace(hour=21)]
        self.assertEqual(self.batch(cadence=night), [])
        self.assertEqual(self.entry(winner)["attempts"], 0)
        self.assertEqual(self.batch(cadence=self.night([self.now])), [winner])

    def reserve_copy(self, number):
        queue = self.book.worksheet.return_value
        reserve = Mock(id=38)
        stamp, text = self.rows[number - 1][:2]
        reserve.get_all_values.return_value = [list(RESERVE_HEADERS), [stamp, text, "queued"]]
        self.book.worksheet.side_effect = lambda name: reserve if name == RESERVE_TAB else queue
        self.rows[number - 1][2] = ""
        return reserve

    def test_queued_copy_of_archived_low_score_needs_fresh_approval_and_recheck(self):
        original = self.submit(41.25, age=72)
        self.assertEqual(self.batch(), [])
        self.assertEqual(self.entry(original)["state"], "skipped")
        self.reserve_copy(original)
        self.assertEqual(self.batch(cadence=self.night()), [original])
        self.assertEqual(self.request.call_count, 3)
        self.assertTrue(self.poster.publish_confession.call_args.args[0].from_reserve)

    def test_night_prioritizes_today_over_a_higher_scored_queued_reserve(self):
        original = self.submit(41.25, age=72)
        self.assertEqual(self.batch(), [])
        self.reserve_copy(original)
        self.ratings[self.rows[original - 1][1]] = 90
        fresh = self.submit(48.75)
        self.assertEqual(self.batch(cadence=self.night()), [fresh])
        self.assertEqual(self.request.call_count, 3)

    def test_reserve_recovery_requires_exact_match_and_never_reopens_unsafe(self):
        unsafe = self.submit(None, age=72)
        self.assertEqual(self.batch(), [])
        reserve = self.reserve_copy(unsafe)
        with patch.object(SubmissionSheet, "stage_reserve", return_value=False):
            self.assertEqual(self.batch(cadence=self.night()), [])
            self.request.assert_not_called()
            self.queue[2][QUEUE_COLUMNS.index("decision")] = "low_score"
            reserve.get_all_values.return_value[1][0] = self.now.isoformat()
            self.assertEqual(self.batch(cadence=self.night()), [])
            self.request.assert_not_called()

    def test_no_today_candidate_allows_last_reserve_with_ordinary_checks(self):
        self.submit(None)
        self.submit(41.25, age=24)

        def arrive(*, keep_one):
            self.assertFalse(keep_one)
            self.submit(75, age=48)
            return True

        with patch.object(SubmissionSheet, "stage_reserve", side_effect=arrive) as stage:
            self.assertEqual(self.batch(cadence=self.night()), [4])
        stage.assert_called_once()
        self.assertEqual(self.entry(2)["state"], "skipped")
        self.assertEqual(self.entry(3)["state"], "skipped")

    def test_paced_selection_prefers_standard_quality_and_then_uses_the_safe_fallback(self):
        ordinary = self.submit(63.75, age=24)
        strong = self.submit(65)
        unsafe = self.submit(None)
        cadence = decide_cadence(self.now, [])
        self.assertEqual(self.batch(cadence=cadence), [strong])
        self.assertEqual(self.entry(ordinary)["state"], "review")
        self.assertEqual(self.entry(unsafe)["state"], "skipped")
        later_slot = decide_cadence(self.now, [self.now - timedelta(hours=3)])
        self.assertEqual(self.batch(cadence=later_slot), [ordinary])
        self.request.assert_not_called()

    def test_drought_does_not_make_a_sub_50_post_eligible(self):
        weak = self.submit(41.25, age=24)
        ordinary = self.submit(50)
        drought = decide_cadence(self.now, [self.now - timedelta(hours=72)])
        self.assertEqual(self.batch(cadence=drought), [ordinary])
        self.assertEqual(self.entry(weak)["state"], "skipped")

    def test_review_filters_a_reserve_and_stages_at_most_one(self):
        def arrive(*, keep_one):
            self.assertFalse(keep_one)
            self.submit(None)
            return True

        drought = decide_cadence(self.now, [self.now - timedelta(hours=100)])
        with patch.object(SubmissionSheet, "stage_reserve", side_effect=arrive) as stage:
            self.assertEqual(self.batch(cadence=drought), [])
        stage.assert_called_once_with(keep_one=False)
        self.assertEqual(self.entry(2)["state"], "skipped")

    def test_no_reserve_or_evaluation_during_cadence_hold(self):
        self.submit(85)
        cadence = decide_cadence(self.now, [self.now - timedelta(minutes=2)])
        with patch.object(SubmissionSheet, "stage_reserve") as stage:
            self.assertEqual(self.batch(cadence=cadence), [])
        stage.assert_not_called()
        self.request.assert_not_called()
        self.assertEqual(self.queue, [])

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

    def test_archiving_reused_rows_recovers_six_new_unreviewed_submissions(self):
        old_submit = (self.now - timedelta(days=2)).isoformat()
        old_review = (self.now - timedelta(days=1)).isoformat()
        self.queue = [
            [QUEUE_MARKER, 0, 7],
            ROW_NUMBER_COLUMNS.copy(),
            *[[row, old_submit, "skipped", 0, old_review] for row in (7, 8, 9, 10)],
        ]
        self.book.worksheet.side_effect = None
        self.book.worksheet.return_value = Mock(id=27, row_count=100, col_count=26)
        self.book.worksheet.return_value.get_all_values.side_effect = lambda **kw: deepcopy(
            self.queue
        )
        recovered = [self.submit(score) for score in (None, 48.75, 85, 50, 70, 90)]
        self.assertCountEqual(self.batch(), [4, 6])
        self.assertEqual(self.request.call_count, 6)
        self.assertEqual(self.batch(), [7])
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(
            [self.entry(row)["state"] for row in recovered],
            [
                "skipped",
                "skipped",
                "published",
                "review",
                "published",
                "published",
            ],
        )
        self.assertEqual(
            [self.rows[row - 1][2] for row in recovered], ["0", "0", "1", "", "1", "1"]
        )
        self.assertEqual(self.rows[0][4], "15")
        self.assertEqual(self.queue[1], QUEUE_COLUMNS)

    def test_moved_historical_hold_and_receipt_do_not_apply_to_reused_row_numbers(self):
        self.submit(90)
        self.submit(75, status="0")
        self.submit(50)
        published = self.submit(85)
        self.assertEqual(self.batch(), [published])
        timestamp, text, *_ = self.rows[published - 1]
        self.rows[1:5] = self.rows[3:5] + self.rows[1:3]
        newest = self.submit(80)
        self.assertEqual(self.batch(), [newest])
        self.assertEqual(self.entry(2)["state"], "review")
        self.assertEqual(self.entry(3)["state"], "published")
        self.assertEqual(self.entry(4)["state"], "historical")
        self.assertEqual(self.rows[3][2], "")
        self.assertEqual(self.rows[2][:3], [timestamp, text, "1"])
        self.assertEqual(self.batch(), [])

    def test_uncertain_publication_cannot_be_reconciled_by_a_reused_row(self):
        unresolved = self.submit(85)
        self.poster.publish_confession.return_value = False
        self.poster.publication_uncertain = True
        with self.assertRaises(RuntimeError):
            self.batch()
        self.submit(85, status="1")
        self.rows[1], self.rows[2] = self.rows[2], self.rows[1]
        with self.assertRaisesRegex(RuntimeError, "read submissions"):
            self.batch()
        self.poster.publish_confession.assert_not_called()
        self.assertEqual(self.rows[unresolved][2], "")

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
        self.assertEqual(self.entry(valid[0])["state"], "published")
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
        self.assertEqual(self.entry(others[0])["state"], "published")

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

    def test_media_hold_survives_model_change_and_new_submissions_progress(self):
        held = self.submit(85)
        self.poster.publish_confession.side_effect = MediaReviewRequired
        self.assertEqual(self.batch(success=False), [held])
        before = self.entry(held)
        self.poster.publish_confession.side_effect = None
        with patch.dict(os.environ, {"MODEL_NAME": "offline-candidate-model"}):
            self.assertEqual(self.batch(), [])
            self.request.assert_not_called()
            self.assertEqual(self.entry(held), before)
            new = self.submit(75)
            self.assertEqual(self.batch(), [new])
            self.assertEqual(self.request.call_count, 2)
            self.assertEqual(self.entry(held), before)

    def test_failed_attempts_survive_model_and_credential_changes(self):
        item = self.submit(85)
        self.poster.publish_confession.return_value = False
        self.assertEqual(self.batch(success=False), [item])
        with patch.dict(os.environ, {"MODEL_NAME": "offline-candidate-model"}):
            self.assertEqual(self.batch(success=False), [item])
            self.assertEqual(self.entry(item)["attempts"], 2)
            with patch.dict(os.environ, {"NVIDIA_API_KEY": "rotated-offline-key"}):
                self.assertEqual(self.batch(success=False), [item])
                self.assertEqual(self.entry(item)["attempts"], 3)
                self.assertEqual(self.entry(item)["decision"], "failed_attempts")
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(item)["state"], "review")
        self.assertEqual(self.entry(item)["attempts"], 3)

    def test_operational_hold_without_legacy_cache_evidence_requires_editor_action(self):
        held = self.submit(85)
        self.poster.publish_confession.side_effect = MediaReviewRequired
        self.assertEqual(self.batch(success=False), [held])
        stored = next(row for row in self.queue[2:] if row[0] == held)
        stored[QUEUE_COLUMNS.index("token")] = ""
        stored[QUEUE_COLUMNS.index("content_key")] = ""
        self.poster.publish_confession.side_effect = None
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(held)["decision"], "media_review")
        self.rows[held - 1][3] = "1"
        self.assertEqual(self.batch(), [held])
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.entry(held)["state"], "published")

    def test_legacy_high_score_hold_survives_model_change_without_decision_or_key(self):
        held = self.submit(85)
        self.poster.publish_confession.side_effect = MediaReviewRequired
        self.assertEqual(self.batch(success=False), [held])
        stored = next(row for row in self.queue[2:] if row[0] == held)
        stored[QUEUE_COLUMNS.index("decision")] = ""
        stored[QUEUE_COLUMNS.index("content_key")] = ""
        self.poster.publish_confession.side_effect = None
        with patch.dict(os.environ, {"MODEL_NAME": "offline-candidate-model"}):
            self.assertEqual(self.batch(), [])
            self.request.assert_not_called()
        self.assertEqual(self.entry(held)["state"], "review")
        self.assertEqual(self.entry(held)["attempts"], 1)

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

    def test_copy_of_a_published_post_never_reaches_the_model_or_publisher(self):
        first = self.submit(85)
        self.assertEqual(self.batch(), [first])
        copy = self.submit(85)
        self.rows[copy - 1][1] = self.rows[first - 1][1].upper().replace(".", "!")
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(copy)["decision"], "duplicate")
        self.assertEqual(self.entry(copy)["state"], "skipped")
        self.assertEqual(self.entry(copy)["duplicate_of"], first)
        self.assertEqual(self.rows[0][4], "13")

    def test_receipt_keeps_original_key_when_published_source_is_edited(self):
        first = self.submit(85)
        original = self.rows[first - 1][1]
        self.poster.last_feed_media_id = "confirmed_feed_123"
        self.batch()
        receipt = self.entry(first)
        self.assertEqual(receipt["media_id"], "confirmed_feed_123")
        self.assertEqual(receipt["content_key"], content_key(original))
        self.assertTrue(receipt["published_at"])
        self.rows[first - 1][1] = "Edited historical source."
        copy = self.submit(85)
        self.rows[copy - 1][1] = original
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(copy)["decision"], "duplicate")

    def test_local_exclusions_do_not_block_a_later_eligible_submission(self):
        short = [self.submit(75) for _ in range(5)]
        for number in short:
            self.rows[number - 1][1] = "Too short."
        eligible = self.submit(85)
        self.assertEqual(self.batch(), [eligible])
        self.assertEqual(self.request.call_count, 2)
        for number in short:
            self.assertEqual(self.entry(number)["decision"], "too_short")
            self.assertEqual(self.entry(number)["state"], "skipped")

    def test_unknown_active_history_holds_a_new_copy_without_model_calls(self):
        blank = self.submit(85)
        restored = self.submit(85, status="RESTORED")
        for original in (blank, restored):
            copy = self.submit(85)
            self.rows[copy - 1][1] = self.rows[original - 1][1]
            self.assertEqual(self.batch(), [])
            self.request.assert_not_called()
            self.assertEqual(self.entry(copy)["decision"], "publication_unverified")
            self.assertEqual(self.entry(copy)["state"], "review")
            self.assertEqual(self.entry(copy)["duplicate_of"], original)
            self.assertEqual(self.batch(), [])
            self.request.assert_not_called()

    def test_reconciled_uncertain_receipt_blocks_original_after_source_edit(self):
        first = self.submit(85)
        original = self.rows[first - 1][1]
        self.poster.publish_confession.return_value = False
        self.poster.publication_uncertain = True
        with self.assertRaises(RuntimeError):
            self.batch()
        self.rows[first - 1][2] = "1"
        self.rows[0][4] = "13"
        self.assertEqual(self.batch(), [])
        self.rows[first - 1][1] = "Edited after manual reconciliation."
        self.poster.publish_confession.return_value = True
        self.poster.publication_uncertain = False
        copy = self.submit(85)
        self.rows[copy - 1][1] = original
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(copy)["decision"], "duplicate")
        self.assertEqual(self.entry(copy)["duplicate_of"], first)
        self.assertEqual(self.rows[0][4], "13")

    def test_short_published_copy_with_removed_apostrophe_is_skipped(self):
        first = self.submit(85)
        original = "I can't find my cycle, but my wing has a new mystery to solve tonight."
        self.rows[first - 1][1] = original
        self.ratings[original] = 85
        self.assertEqual(self.batch(), [first])
        copy = self.submit(85)
        self.rows[copy - 1][1] = original.replace("'", "")
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
        self.assertEqual(self.entry(copy)["decision"], "duplicate")

    def test_low_score_retains_components_and_does_not_need_reassessment(self):
        low = self.submit(48.75)
        self.assertEqual(self.batch(), [])
        saved = self.entry(low)
        self.assertEqual(saved["score"], 48.75)
        self.assertEqual(saved["decision"], "low_score")
        self.assertEqual(
            json.loads(saved["ratings"]), dict(zip(FIELDS, RATINGS[48.75], strict=True))
        )
        self.assertEqual(saved["token"], "")
        self.assertEqual(self.batch(), [])
        self.request.assert_not_called()
