import base64
import os
import traceback
import unittest
from unittest.mock import patch

import gspread
from gspread.utils import ValueRenderOption, rowcol_to_a1

from iitkqc.integrations.queue_tab import QUEUE_MARKER, QUEUE_TAB
from iitkqc.integrations.sheets import SubmissionSheet, submission_time
from iitkqc.models import Confession


class AuthenticationTests(unittest.TestCase):
    def test_environment_credentials_stay_in_memory(self):
        encoded = base64.b64encode(b'{"type":"test"}').decode()
        with (
            patch.dict(os.environ, GOOGLE_SHEETS_CREDENTIALS_FILE=encoded),
            patch.object(gspread, "service_account_from_dict") as authenticate,
            patch("builtins.open") as open_file,
        ):
            SubmissionSheet("offline")
        authenticate.assert_called_once_with({"type": "test"})
        open_file.assert_not_called()

    def test_invalid_credentials_do_not_expose_provider_details(self):
        with (
            patch.object(gspread, "service_account", side_effect=ValueError("private detail")),
            patch("builtins.print") as output,
            self.assertRaisesRegex(RuntimeError, "authenticate") as failure,
        ):
            SubmissionSheet("offline", "test.json")
        self.assertNotIn("private detail", "".join(traceback.format_exception(failure.exception)))
        output.assert_not_called()


class FormTests(unittest.TestCase):
    def setUp(self):
        with patch.object(gspread, "service_account") as authenticate:
            self.reader = SubmissionSheet("offline", "test.json")
        authenticate.assert_called_once_with(filename="test.json")
        self.book = self.reader.client.open_by_url.return_value
        self.book.timezone = "Asia/Kolkata"
        self.book.locale = "en_IN"
        self.book.worksheet.side_effect = gspread.WorksheetNotFound
        self.book.batch_update.side_effect = self.apply_batch
        self.queue = self.book.worksheet.return_value
        self.queue.get_all_values.return_value = []
        self.form = self.book.get_worksheet.return_value
        self.form.id = 0
        self.header = ["Timestamp", "Your Confession", "Status", "Post", "8", "token"]
        self.form.row_values.return_value = self.header
        self.form.col_values.return_value = []
        self.form.batch_get.side_effect = self.batch_get

    def batch_get(self, ranges):
        rows = self.form.get_all_values.return_value
        return [[rows[int(spec.split(":")[0]) - 1]] for spec in ranges]

    def apply_batch(self, body):
        self.form_writes = {}
        self.queue_writes = {}
        for request in body["requests"]:
            if "addSheet" in request:
                props = request["addSheet"]["properties"]
                self.assertEqual(props["title"], QUEUE_TAB)
                self.queue.id = props["sheetId"]
                self.queue.row_count = props["gridProperties"]["rowCount"]
                self.book.worksheet.side_effect = None
                continue
            update = request["updateCells"]
            start = update["start"]
            self.assertEqual(update["fields"], "userEnteredValue")
            form = start["sheetId"] == self.form.id
            if not form:
                self.assertEqual(start["sheetId"], self.queue.id)
            target = (self.form if form else self.queue).get_all_values.return_value
            for index, row in enumerate(update["rows"], start["rowIndex"]):
                values = [
                    next(iter(cell.get("userEnteredValue", {}).values()), "")
                    for cell in row["values"]
                ]
                if form:
                    [value] = values
                    column = start["columnIndex"]
                    self.form_writes[rowcol_to_a1(index + 1, column + 1)] = value
                    target[index][column : column + 1] = [str(value)]
                else:
                    self.assertEqual(start["columnIndex"], 0)
                    target[index : index + 1] = [values]
                    if index >= 2:
                        self.queue_writes[values[0]] = values

    def prepare(self, *rows):
        self.form.get_all_values.return_value = [self.form.row_values.return_value, *rows]
        posts = self.reader.pending_submissions()
        self.reader.save_queue()
        self.book.batch_update.reset_mock()
        return posts

    def assert_combined_update(self, expected_form, expected_states):
        self.form.batch_update.assert_not_called()
        self.book.batch_update.assert_called_once()
        self.assertEqual(self.form_writes, expected_form)
        self.assertEqual({n: row[2] for n, row in self.queue_writes.items()}, expected_states)
        for row in self.queue_writes.values():
            self.assertEqual(row[-1], "")

    def test_manual_priority_in_sheet_order_then_pending_tail_newest_first(self):
        self.form.get_all_values.return_value = [
            self.header,
            ["a", "old pending"],
            ["b", "old priority", " ", " 1 "],
            ["c", "skipped", "0", "1"],
            ["d", "published", " 1 "],
            ["e", "short row"],
            ["f", "priority", "", "1"],
            ["g", " newest ", "", "yes"],
        ]
        self.assertEqual(
            self.reader.pending_submissions(),
            [
                Confession("b", 3, "old priority", force_post=True),
                Confession("f", 7, "priority", force_post=True),
                Confession("g", 8, " newest "),
                Confession("e", 6, "short row"),
            ],
        )
        self.form.row_values.assert_not_called()

    def test_empty_or_header_only_has_no_submissions(self):
        for rows in ([], [self.header]):
            self.form.get_all_values.return_value = rows
            self.assertEqual(self.reader.pending_submissions(), [])
        self.book.batch_update.assert_not_called()

    def test_migration_keeps_pending_gaps_and_manual_exceptions_after_reload(self):
        posts = self.prepare(
            ["a", "legacy pending"],
            ["b", "old priority", "", "1"],
            ["c", "processed", "0"],
            ["d", "waiting"],
            ["e", "another"],
            ["f", "newest"],
        )
        self.assertEqual([post.row_num for post in posts], [3, 7, 6, 5])
        self.assertEqual(self.queue.get_all_values.return_value[0], [QUEUE_MARKER, 0, 5])
        self.reader.save_queue()
        self.book.batch_update.assert_not_called()
        self.reader.queue_entries[5].score = 72.5
        self.reader.queue_entries[5].state = "ready"
        self.reader.save_queue()
        self.assertEqual(list(self.queue_writes), [5])
        self.form.get_all_values.return_value[5].append("1")
        self.form.get_all_values.return_value.append(["g", "just arrived"])
        again = self.reader.pending_submissions()
        self.assertEqual([post.row_num for post in again], [3, 8, 7, 5])
        self.assertEqual(self.reader.queue_entries[5].score, 72.5)
        self.assertEqual(self.reader.queue_entries[5].state, "ready")
        self.assertNotIn("old priority", str(self.queue.get_all_values.return_value))
        self.assertNotIn("waiting", str(self.queue.get_all_values.return_value))

    def test_native_dates_override_display_text_and_use_workbook_timezone(self):
        self.book.timezone = "UTC"
        self.form.col_values.return_value = ["Timestamp", 46375.5, "unknown"]
        self.prepare(["display date", "regular"], ["unknown", "another"])
        self.form.col_values.assert_called_once_with(
            1, value_render_option=ValueRenderOption.unformatted
        )
        self.assertEqual(self.reader.queue_entries[2].submitted_at, "2026-12-19T17:30:00+05:30")
        self.assertEqual(self.reader.queue_entries[3].submitted_at, "")
        self.form.col_values.return_value = ["Timestamp", "", "unknown"]
        self.form.get_all_values.return_value[1][0] = ""
        self.reader.pending_submissions()
        self.assertEqual(self.reader.queue_entries[2].submitted_at, "")

    def test_locale_aware_text_dates_and_unknown_values(self):
        for raw, locale, expected in (
            ("03/04/2026 2:25 PM", "en_IN", "2026-04-03T14:25:00+05:30"),
            ("03/04/2026 14:25:10", "en_US", "2026-03-04T14:25:10+05:30"),
            ("2026-12-19T10:00:00Z", "en_US", "2026-12-19T15:30:00+05:30"),
            ("invalid", "en_US", ""),
            (True, "en_IN", ""),
            (None, "en_IN", ""),
            (float("inf"), "en_IN", ""),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(submission_time(raw, "Asia/Kolkata", locale), expected)

    def test_aliases_shifted_status_and_metadata_gaps(self):
        for alias in ("Manual_post", "FORCE-POST", " Priority post ", "Bypass_AI"):
            with self.subTest(alias=alias):
                header = ["Timestamp", "Confession", alias, "STATUS", "", "7", "", "2", "token"]
                self.form.get_all_values.return_value = [header, ["a", "test", "1", ""]]
                self.form.row_values.return_value = header
                [post] = self.reader.pending_submissions()
                self.assertTrue(post.force_post)
                self.assertEqual(self.reader.get_count(), 7)
                self.assertEqual(self.reader.get_instagram_access_token(), "token")
                self.reader.set_instagram_access_token("updated")
                self.form.batch_update.assert_called_with(
                    [{"range": "I1", "values": [["updated"]]}]
                )

    def test_legacy_sheet_without_priority_column(self):
        self.form.row_values.return_value = ["Timestamp", "Confession", "", "0", "token"]
        self.assertEqual(self.reader.get_count(), 0)
        self.assertEqual(self.reader.get_instagram_access_token(), "token")
        [post] = self.prepare(*([[]] * 21), ["a", "test"])
        post.count = self.reader.get_count() + 1
        self.reader.begin_attempt(post)
        self.book.batch_update.reset_mock()
        self.reader.record_post(post)
        self.assert_combined_update({"D1": 1, "C23": 1}, {23: "published"})

    def test_missing_metadata_does_not_repurpose_the_priority_column(self):
        self.form.row_values.return_value = [*self.header[:4], "", "token"]
        self.assertEqual(self.reader.get_count(), 0)
        self.form.row_values.return_value = [*self.header[:3], "8", "Post"]
        self.assertEqual(self.reader.get_instagram_access_token(), "")
        self.reader.set_instagram_access_token("updated")
        self.form.batch_update.assert_called_once_with([{"range": "F1", "values": [["updated"]]}])

    def test_success_updates_count_status_and_priority_together_and_rereads_count(self):
        [post] = self.prepare(*([[]] * 25), ["a", "test", "", "1"])
        post.count = self.reader.get_count() + 1
        self.reader.begin_attempt(post)
        self.book.batch_update.reset_mock()
        self.reader.record_post(post)
        self.assert_combined_update({"E1": 9, "C27": 1, "D27": ""}, {27: "published"})
        self.assertEqual(self.reader.get_count(), 9)
        self.reader.client.open_by_url.assert_called_once_with("offline")

    def test_skipped_rows_only_update_status(self):
        self.reader.mark_skipped([])
        self.form.row_values.assert_not_called()
        self.prepare(*([[]] * 3), ["a", "first"], *([[]] * 17), ["b", "last"])
        self.reader.queue_entries[5].token = "previous review"
        self.reader.mark_skipped([5, 23])
        self.form.batch_get.assert_called_once_with(["5:5", "23:23"])
        self.assert_combined_update({"C5": 0, "C23": 0}, {5: "skipped", 23: "skipped"})

    def test_before_publication_recheck_timestamp_text_status_and_priority(self):
        row = ["a", "original", "", "1"]
        [post] = self.prepare(row)
        for index, replacement in enumerate(("b", "edited", "0", "")):
            with self.subTest(column=index):
                original = row[index]
                row[index] = replacement
                with self.assertRaisesRegex(RuntimeError, "reserve a publication"):
                    self.reader.begin_attempt(post)
                row[index] = original
        self.book.batch_update.assert_not_called()
        self.assertEqual(self.reader.queue_entries[2].attempts, 0)

    def test_row_edits_abort_entire_record_or_skip_without_overwriting_the_form(self):
        row = ["a", "original"]
        [post, *_] = self.prepare(["b", "other"], row)
        post.count = self.reader.get_count() + 1
        self.reader.begin_attempt(post)
        self.book.batch_update.reset_mock()
        row[1] = "changed"
        with self.assertRaisesRegex(RuntimeError, "published post"):
            self.reader.record_post(post)
        with self.assertRaisesRegex(RuntimeError, "skipped submissions"):
            self.reader.mark_skipped([2, 3])
        self.book.batch_update.assert_not_called()
        self.assertEqual(self.reader.queue_entries[3].state, "publishing")
        self.assertEqual(self.reader.queue_entries[2].state, "pending")

    def test_counter_conflict_leaves_the_attempt_reserved_for_reconciliation(self):
        [post] = self.prepare(["a", "test"])
        post.count = self.reader.get_count() + 1
        self.reader.begin_attempt(post)
        self.book.batch_update.reset_mock()
        self.header[4] = "9"
        with self.assertRaisesRegex(RuntimeError, "published post"):
            self.reader.record_post(post)
        self.book.batch_update.assert_not_called()
        with patch("builtins.print"), self.assertRaises(RuntimeError):
            self.reader.pending_submissions()
        self.book.batch_update.assert_not_called()

    def test_only_confirmed_failures_can_be_retried_after_reload(self):
        retry, uncertain, interrupted = self.prepare(
            ["a", "first", "", "1"], ["b", "second", "", "1"], ["c", "third"]
        )
        self.reader.begin_attempt(retry)
        self.reader.record_failure(retry, uncertain=False)
        self.reader.begin_attempt(uncertain)
        self.reader.record_failure(uncertain, uncertain=True)
        self.reader.begin_attempt(interrupted)
        self.assertEqual(
            [entry.state for entry in self.reader.queue_entries.values()],
            ["retry", "uncertain", "publishing"],
        )
        self.book.batch_update.reset_mock()
        rows = self.form.get_all_values.return_value
        with patch("builtins.print"):
            with self.assertRaises(RuntimeError):
                self.reader.pending_submissions()
            rows[2][2] = "0"
            with self.assertRaises(RuntimeError):
                self.reader.pending_submissions()
            rows[3].append("0")
        self.book.batch_update.assert_not_called()
        [again] = self.reader.pending_submissions()
        self.assertEqual(again, retry)
        self.reader.begin_attempt(again)
        self.assertEqual(self.reader.queue_entries[2].attempts, 2)
        self.assertEqual(self.reader.get_count(), 8)

    def test_unresolved_attempt_cannot_be_hidden_by_a_blank_or_deleted_source(self):
        [post, *_] = self.prepare(["a", "first"], ["b", "second"])
        self.reader.begin_attempt(post)
        rows = self.form.get_all_values.return_value
        for replacement in (["b", "", ""], ["b", "second", "hold"]):
            rows[-1] = replacement
            with patch("builtins.print"), self.assertRaises(RuntimeError):
                self.reader.pending_submissions()
        rows.pop()
        with patch("builtins.print"), self.assertRaises(RuntimeError):
            self.reader.pending_submissions()

    def test_invalid_rows_and_missing_post_number_cannot_modify_header(self):
        with self.assertRaises(ValueError):
            self.reader.mark_skipped([1, 4])
        with self.assertRaises(ValueError):
            self.reader.record_post(Confession("a", 1, "test", count=9))
        with self.assertRaises(ValueError):
            self.reader.record_post(Confession("a", 2, "test"))
        self.form.batch_update.assert_not_called()
        self.book.batch_update.assert_not_called()

    def test_bad_header_or_count_does_not_reset_numbering(self):
        for header in (
            [],
            self.header[:4],
            ["Timestamp", "Confession", "Post", "8", "token"],
            [*self.header[:4], "bad count", "token"],
            [*self.header[:4], "-1", "token"],
        ):
            self.form.row_values.return_value = header
            with self.assertRaisesRegex(RuntimeError, "post count"):
                self.reader.get_count()

    def test_sheet_errors_propagate_without_private_details(self):
        _, post = self.prepare(["a", "first"], ["b", "second"])
        post.count = 9
        self.reader.begin_attempt(post)
        self.form.get_all_values.side_effect = OSError("private detail")
        self.form.batch_update.side_effect = OSError("private detail")
        self.book.batch_update.side_effect = OSError("private detail")
        with patch("builtins.print") as output:
            with self.assertRaisesRegex(RuntimeError, "submissions") as failure:
                self.reader.pending_submissions()
            self.assertNotIn(
                "private detail", "".join(traceback.format_exception(failure.exception))
            )
            with self.assertRaisesRegex(RuntimeError, "published post"):
                self.reader.record_post(post)
            with self.assertRaisesRegex(RuntimeError, "skipped submissions"):
                self.reader.mark_skipped([3])
            with self.assertRaisesRegex(RuntimeError, "Instagram token"):
                self.reader.set_instagram_access_token("updated")
            self.form.row_values.side_effect = OSError("private detail")
            with self.assertRaisesRegex(RuntimeError, "post count"):
                self.reader.get_count()
            with self.assertRaisesRegex(RuntimeError, "Instagram token"):
                self.reader.get_instagram_access_token()
        output.assert_not_called()
