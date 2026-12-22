import base64
import json
import os
import traceback
import unittest
from dataclasses import astuple
from datetime import datetime
from unittest.mock import Mock, patch

import gspread
from gspread.utils import ValueRenderOption, rowcol_to_a1

from iitkqc.editorial.duplicates import content_key
from iitkqc.integrations.queue_tab import (
    LEGACY_QUEUE_COLUMNS,
    QUEUE_COLUMNS,
    QUEUE_MARKER,
    QUEUE_TAB,
    ROW_NUMBER_COLUMNS,
    QueueEntry,
)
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
        self.form.title = "Form responses"
        self.book.worksheets.return_value = [self.form]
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
                self.queue.col_count = props["gridProperties"]["columnCount"]
                self.book.worksheet.side_effect = None
                continue
            if "appendDimension" in request:
                growth = request["appendDimension"]
                self.assertEqual(growth["sheetId"], self.queue.id)
                attribute = "row_count" if growth["dimension"] == "ROWS" else "col_count"
                setattr(self.queue, attribute, getattr(self.queue, attribute) + growth["length"])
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
            self.assertEqual(row[7], "")

    def history_source(self, sheet_id=1, title="Archive", header=None):
        source = Mock()
        source.id = sheet_id
        source.title = title
        source.row_count = 100
        source.row_values.return_value = header or ["Timestamp", "Your Confession", "Status"]
        source.get.return_value = []
        source.batch_get.return_value = [[]]
        return source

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
        self.book.worksheets.assert_not_called()
        self.form.col_values.assert_not_called()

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
            ("03/04/2026", "en_IN", "2026-04-03T00:00:00+05:30"),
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

    def test_receipt_and_evaluation_survive_reload_and_share_the_form_update_batch(self):
        [post] = self.prepare(["a", " Original   SOURCE text ", "", "1"])
        post.count = self.reader.get_count() + 1
        ratings = json.dumps(
            {
                "sendability": 4,
                "relatability": 3,
                "storytelling": 2,
                "emotional_impact": 4,
                "iitk_specificity": 3,
            }
        )
        entry = self.reader.queue_entries[2]
        entry.decision = "ready"
        entry.ratings = ratings
        entry.score = 81.25
        entry.token = "cached evaluation"
        self.reader.begin_attempt(post)
        self.book.batch_update.reset_mock()
        published_at = datetime.fromisoformat("2026-12-19T17:23:46+05:30")
        with patch("iitkqc.integrations.sheets.datetime") as clock:
            clock.now.return_value = published_at
            self.reader.record_post(post, media_id="179000123")
        self.assert_combined_update({"E1": 9, "C2": 1, "D2": ""}, {2: "published"})
        receipt = self.reader.queue_entries[2]
        self.assertEqual(receipt.decision, "published")
        self.assertEqual(receipt.ratings, ratings)
        self.assertEqual(receipt.score, 81.25)
        self.assertEqual(receipt.media_id, "179000123")
        self.assertEqual(receipt.published_at, published_at.isoformat())
        self.assertEqual(receipt.content_key, content_key("original source TEXT"))
        self.assertEqual(receipt.attempts, 1)
        self.assertEqual(self.reader.published_content, {receipt.content_key: 2})
        self.assertEqual(self.reader.published_texts, [(2, post.text)])
        self.assertNotIn(post.text, str(self.book.batch_update.call_args))

        self.assertEqual(self.reader.pending_submissions(), [])
        self.assertEqual(self.reader._queue.entries[receipt.source_key], receipt)
        self.assertEqual(self.reader.published_content, {receipt.content_key: 2})
        self.assertEqual(self.reader.published_texts, [(2, post.text)])

    def test_legacy_success_without_feed_id_still_stores_a_timestamp_and_source_key(self):
        [post] = self.prepare(["a", "legacy source"])
        post.count = 9
        self.reader.begin_attempt(post)
        self.reader.record_post(post)
        receipt = self.reader.queue_entries[2]
        self.assertEqual(receipt.media_id, "")
        self.assertEqual(receipt.decision, "published")
        self.assertIsNotNone(datetime.fromisoformat(receipt.published_at).utcoffset())
        self.assertEqual(receipt.content_key, content_key(post.text))

    def test_failed_receipt_batch_keeps_reservation_counter_status_and_history_unchanged(self):
        [post] = self.prepare(["a", "private source text", "", "1"])
        post.count = 9
        self.reader.begin_attempt(post)
        previous = self.reader.queue_entries.copy()
        self.book.batch_update.reset_mock()
        self.book.batch_update.side_effect = OSError("private provider detail")
        with patch("builtins.print") as output:
            with self.assertRaisesRegex(RuntimeError, "published post") as failure:
                self.reader.record_post(post, media_id="179000123")
        self.book.batch_update.assert_called_once()
        self.assertEqual(self.reader.queue_entries, previous)
        self.assertEqual(list(self.reader._queue.entries.values()), list(previous.values()))
        self.assertEqual(self.header[4], "8")
        self.assertEqual(self.form.get_all_values.return_value[1][2:], ["", "1"])
        self.assertEqual(self.reader.published_content, {})
        self.assertEqual(self.reader.published_texts, [])
        self.assertNotIn("private", "".join(traceback.format_exception(failure.exception)))
        output.assert_not_called()
        with patch("builtins.print"), self.assertRaisesRegex(RuntimeError, "read submissions"):
            self.reader.pending_submissions()

    def test_invalid_feed_receipt_cannot_commit_a_counter_or_status(self):
        [post] = self.prepare(["a", "source text"])
        post.count = 9
        self.reader.begin_attempt(post)
        self.book.batch_update.reset_mock()
        for media_id in (True, 123, "private source text", "=123"):
            with self.subTest(media_id=media_id):
                with self.assertRaisesRegex(RuntimeError, "published post"):
                    self.reader.record_post(post, media_id=media_id)
        self.book.batch_update.assert_not_called()
        self.assertEqual(self.reader.queue_entries[2].state, "publishing")
        self.assertEqual(self.header[4], "8")

    def test_published_history_covers_old_form_rows_and_saved_receipts_without_pending_text(self):
        old_source = " Previously  Published Source "
        saved_source = "published receipt source"
        absent_source = "source removed after publication"
        replacement = "changed after publication"
        self.book.worksheet.side_effect = None
        self.queue.id = 7
        self.queue.row_count = 100
        self.queue.col_count = len(QUEUE_COLUMNS)
        self.queue.get_all_values.return_value = [
            [QUEUE_MARKER, 0, 5],
            ROW_NUMBER_COLUMNS,
            list(
                astuple(QueueEntry(3, "", "published", content_key=content_key(saved_source)))[:-1]
            ),
            list(
                astuple(QueueEntry(4, "", "published", content_key=content_key("old source")))[:-1]
            ),
            list(
                astuple(QueueEntry(99, "", "published", content_key=content_key(absent_source)))[
                    :-1
                ]
            ),
            list(
                astuple(QueueEntry(6, "", "skipped", content_key=content_key("skipped source")))[
                    :-1
                ]
            ),
        ]
        self.form.get_all_values.return_value = [
            self.header,
            ["a", old_source, " 1 "],
            ["b", saved_source],
            ["c", replacement],
            ["d", "previously published SOURCE", "1"],
            ["e", "skipped source", "0"],
            ["f", "pending source"],
            ["g", "   ", "1"],
            ["h", "\u200b\u200c\u200d\ufeff", "1"],
        ]
        with patch("builtins.print") as output:
            posts = self.reader.pending_submissions()
        self.assertEqual([post.row_num for post in posts], [7])
        self.assertEqual(
            self.reader.published_content,
            {
                content_key(old_source): 2,
                content_key(saved_source): 3,
                content_key("old source"): 4,
                content_key(absent_source): 99,
            },
        )
        self.assertEqual(
            self.reader.published_texts,
            [(2, old_source), (3, saved_source), (5, "previously published SOURCE")],
        )
        self.book.batch_update.assert_not_called()
        output.assert_not_called()

    def test_empty_form_reloads_published_keys_and_does_not_hide_unresolved_receipts(self):
        self.prepare(["a", "published source"])
        key = content_key("published source")
        self.queue.get_all_values.return_value[2] = list(
            astuple(QueueEntry(2, "", "published", content_key=key))
        )
        for rows in ([], [self.header]):
            with self.subTest(rows=rows):
                self.form.get_all_values.return_value = rows
                self.assertEqual(self.reader.pending_submissions(), [])
                self.assertEqual(self.reader.published_content, {key: 2})
                self.assertEqual(self.reader.published_texts, [])
                self.assertEqual(self.reader.queue_entries, {})
        for state in ("publishing", "uncertain"):
            self.queue.get_all_values.return_value[2] = list(astuple(QueueEntry(2, "", state, 1)))
            with patch("builtins.print"), self.assertRaises(RuntimeError):
                self.reader.pending_submissions()
        self.book.batch_update.assert_not_called()

    def test_archive_posted_status_is_history_without_importing_or_requeueing_rows(self):
        archive = self.history_source(header=["Timestamp", "Confession_Text", "Post", "STATUS"])
        archive.batch_get.return_value = [
            [[" Earlier—Published, SOURCE! "], ["skipped history"], ["   "], ["\u200b"]],
            [[" 1 "], ["0"], ["1"], ["1"]],
        ]
        metadata = self.history_source(2, "QC other metadata")
        empty_source = self.history_source(3, "Empty old form")
        empty_source.row_count = 1
        self.book.worksheets.return_value = [self.form, archive, metadata, empty_source]
        self.form.get_all_values.return_value = [
            self.header,
            ["a", "earlier published source"],
            ["b", "unrelated pending"],
        ]

        with patch("builtins.print") as output:
            posts = self.reader.pending_submissions()
        self.assertEqual([post.row_num for post in posts], [3, 2])
        self.assertEqual(self.reader.published_content, {content_key(posts[1].text): 0})
        self.assertEqual(self.reader.published_texts, [(0, " Earlier—Published, SOURCE! ")])
        self.assertEqual(self.reader.unverified_content, {})
        self.assertEqual(self.reader.unverified_texts, [])
        self.assertEqual(set(self.reader.queue_entries), {2, 3})
        self.assertEqual(set(self.reader._sources), {2, 3})
        self.assertEqual(self.reader._queue.entries, {})
        self.book.worksheets.assert_called_once_with()
        archive.row_values.assert_called_once_with(1)
        archive.batch_get.assert_called_once_with(["B2:B", "D2:D"])
        archive.get_all_values.assert_not_called()
        archive.get.assert_not_called()
        metadata.row_values.assert_not_called()
        metadata.batch_get.assert_not_called()
        empty_source.batch_get.assert_not_called()
        self.book.batch_update.assert_not_called()
        output.assert_not_called()

    def test_restored_unknown_and_missing_archive_status_remain_unverified(self):
        archive = self.history_source()
        archive.batch_get.return_value = [
            [["restored source"], ["held source"], ["blank status"], ["short status column"]],
            [["RESTORED"], ["unknown"], [""]],
        ]
        without_status = self.history_source(2, "Old form", ["Confession", "Timestamp"])
        without_status.batch_get.return_value = [[["no status column"]]]
        self.book.worksheets.return_value = [archive, without_status]
        self.form.get_all_values.return_value = [self.header, ["a", "pending"]]

        [post] = self.reader.pending_submissions()
        texts = [
            "restored source",
            "held source",
            "blank status",
            "short status column",
            "no status column",
        ]
        self.assertEqual(post.text, "pending")
        self.assertEqual(self.reader.published_content, {})
        self.assertEqual(self.reader.published_texts, [])
        self.assertEqual(self.reader.unverified_content, {content_key(text): 0 for text in texts})
        self.assertEqual(self.reader.unverified_texts, [(0, text) for text in texts])
        archive.batch_get.assert_called_once_with(["B2:B", "C2:C"])
        without_status.batch_get.assert_called_once_with(["A2:A"])
        self.assertEqual(set(self.reader.queue_entries), {2})
        self.book.batch_update.assert_not_called()

    def test_headerless_legacy_dates_and_text_are_unverified_without_rereading_sample(self):
        legacy = self.history_source(2, "Old submissions", ["01/12/2026 10:00", "first source"])
        legacy.get.return_value = [
            ["02/12/2026 10:00", "second source"],
            ["2026-12-03T10:00:00+05:30", "third source"],
            ["04/12/2026", "fourth source"],
            ["2026-12-05", "fifth source"],
        ]
        legacy.batch_get.return_value = [[["sixth source"], [], ["last source"]]]
        self.book.worksheets.return_value = [legacy]
        self.form.get_all_values.return_value = [self.header, ["a", "pending"]]

        [post] = self.reader.pending_submissions()
        texts = [
            "first source",
            "second source",
            "third source",
            "fourth source",
            "fifth source",
            "sixth source",
            "last source",
        ]
        self.assertEqual(post.text, "pending")
        self.assertEqual(self.reader.published_content, {})
        self.assertEqual(self.reader.unverified_content, {content_key(text): 0 for text in texts})
        self.assertEqual(self.reader.unverified_texts, [(0, text) for text in texts])
        legacy.row_values.assert_called_once_with(1)
        legacy.get.assert_called_once_with("A2:B5")
        legacy.batch_get.assert_called_once_with(["B6:B"])
        legacy.get_all_values.assert_not_called()
        self.assertEqual(set(self.reader.queue_entries), {2})
        self.book.batch_update.assert_not_called()

    def test_small_legacy_source_and_two_tabs_preserve_cross_sheet_duplicates(self):
        archive = self.history_source()
        archive.batch_get.return_value = [
            [["Same—archived, source!"], ["same form source"]],
            [["1"], ["1"]],
        ]
        legacy = self.history_source(2, "Legacy", ["2026-12-01", "same archived source"])
        legacy.row_count = 2
        legacy.get.return_value = [["2026-12-02", "Second—source!"]]
        self.book.worksheets.return_value = [self.form, archive, legacy, archive]
        self.form.get_all_values.return_value = [
            self.header,
            ["a", "same form source", "1"],
            ["b", "SAME ARCHIVED SOURCE"],
            ["c", "second source"],
        ]

        posts = self.reader.pending_submissions()
        self.assertEqual([post.row_num for post in posts], [4, 3])
        self.assertEqual(
            self.reader.published_content,
            {content_key("same form source"): 2, content_key(posts[1].text): 0},
        )
        self.assertEqual(
            self.reader.unverified_content,
            {content_key(posts[1].text): 0, content_key(posts[0].text): 0},
        )
        self.assertEqual(
            self.reader.published_texts,
            [(2, "same form source"), (0, "Same—archived, source!"), (0, "same form source")],
        )
        self.assertEqual(
            self.reader.unverified_texts, [(0, "same archived source"), (0, "Second—source!")]
        )
        archive.batch_get.assert_called_once_with(["B2:B", "C2:C"])
        legacy.get.assert_called_once_with("A2:B2")
        legacy.batch_get.assert_not_called()
        self.assertEqual(set(self.reader.queue_entries), {3, 4})

    def test_unrelated_or_inconsistent_legacy_tabs_are_not_adopted(self):
        for first, sample in (
            (["Metric", "Value"], []),
            (["12", "not a date"], []),
            (["2026-12-01", "only one date row"], []),
            (["2026-12-01", "source"], [["invalid", "not a submission"]]),
            (["2026-12-01", "source"], [["2026-12-02", ""]]),
            (["2026-12-01", "source", "additional column"], []),
        ):
            with self.subTest(first=first, sample=sample):
                source = self.history_source(header=first)
                source.get.return_value = sample
                self.book.worksheets.return_value = [source]
                self.form.get_all_values.return_value = [self.header, ["a", "pending"]]
                self.reader.pending_submissions()
                source.batch_get.assert_not_called()
                self.assertEqual(self.reader.published_content, {})
                self.assertEqual(self.reader.unverified_content, {})

    def test_other_sources_are_not_read_without_eligible_pending_work(self):
        archive = self.history_source()
        self.book.worksheets.return_value = [archive]
        for rows in (
            [],
            [self.header],
            [self.header, ["a", "already posted", "1"]],
            [self.header, ["a", "old gap"], ["b", "skipped", "0"]],
        ):
            with self.subTest(rows=rows):
                self.form.get_all_values.return_value = rows
                self.assertEqual(self.reader.pending_submissions(), [])
        self.book.worksheets.assert_not_called()
        archive.row_values.assert_not_called()
        archive.batch_get.assert_not_called()
        self.book.batch_update.assert_not_called()

    def test_cross_sheet_history_resets_on_each_read_including_no_pending_work(self):
        archive = self.history_source()
        archive.batch_get.return_value = [[["published"], ["unverified"]], [["1"], ["RESTORED"]]]
        self.book.worksheets.return_value = [archive]
        self.form.get_all_values.return_value = [self.header, ["a", "pending"]]
        self.reader.pending_submissions()
        self.assertTrue(self.reader.published_content)
        self.assertTrue(self.reader.unverified_content)
        self.book.worksheets.return_value = []
        self.reader.pending_submissions()
        self.assertEqual(self.reader.published_content, {})
        self.assertEqual(self.reader.published_texts, [])
        self.assertEqual(self.reader.unverified_content, {})
        self.assertEqual(self.reader.unverified_texts, [])
        self.book.worksheets.return_value = [archive]
        self.reader.pending_submissions()
        self.form.get_all_values.return_value = [self.header]
        self.reader.pending_submissions()
        self.assertEqual(self.reader.published_content, {})
        self.assertEqual(self.reader.published_texts, [])
        self.assertEqual(self.reader.unverified_content, {})
        self.assertEqual(self.reader.unverified_texts, [])

    def test_unreadable_or_ambiguous_history_fails_without_exposing_source_details(self):
        for header, failure in (
            (["Timestamp", "Confession", "Status"], OSError("private provider detail")),
            (["Timestamp", "Confession", "Status"], None),
            (["Timestamp", "Confession", "Your Confession"], None),
            (["Timestamp", "Confession", "Status", "Status"], None),
        ):
            with self.subTest(header=header, failure=failure):
                archive = self.history_source(header=header)
                archive.batch_get.side_effect = failure
                self.book.worksheets.return_value = [archive]
                self.form.get_all_values.return_value = [self.header, ["a", "pending"]]
                with patch("builtins.print") as output:
                    with self.assertRaisesRegex(RuntimeError, "read submissions") as caught:
                        self.reader.pending_submissions()
                self.assertNotIn("private", "".join(traceback.format_exception(caught.exception)))
                output.assert_not_called()
                self.book.batch_update.assert_not_called()

    def test_unreadable_recognized_legacy_history_aborts_pending_read(self):
        legacy = self.history_source(header=["2026-12-01", "old source"])
        legacy.get.return_value = [["2026-12-02", "another source"]]
        legacy.batch_get.side_effect = OSError("private source detail")
        self.book.worksheets.return_value = [legacy]
        self.form.get_all_values.return_value = [self.header, ["a", "pending"]]
        with patch("builtins.print") as output:
            with self.assertRaisesRegex(RuntimeError, "read submissions") as caught:
                self.reader.pending_submissions()
        self.assertNotIn("private", "".join(traceback.format_exception(caught.exception)))
        output.assert_not_called()
        self.book.batch_update.assert_not_called()

    def test_legacy_queue_keeps_boundary_and_blocks_unresolved_attempts_before_migration(self):
        self.book.worksheet.side_effect = None
        self.queue.id = 7
        self.queue.row_count = 100
        self.queue.col_count = len(LEGACY_QUEUE_COLUMNS)
        self.queue.get_all_values.return_value = [
            [QUEUE_MARKER, 0, 4],
            LEGACY_QUEUE_COLUMNS,
            [2, "2026-12-19T17:00:00+05:30", "uncertain", 2, "", "", "", "reserved"],
            [4, "", "retry", 3, "", 75, "campus_life", "saved token"],
        ]
        self.form.get_all_values.return_value = [
            self.header,
            ["2026-12-19T17:00:00+05:30", "unresolved source"],
            ["b", "before boundary"],
            ["c", "pending retry"],
            ["d", "already published", "1"],
        ]
        with patch("builtins.print"), self.assertRaises(RuntimeError):
            self.reader.pending_submissions()
        self.book.batch_update.assert_not_called()
        self.form.get_all_values.return_value[1].append("1")
        [post] = self.reader.pending_submissions()
        self.assertEqual(post.row_num, 4)
        self.assertEqual(self.reader.queue_entries[4].attempts, 3)
        self.assertEqual(self.reader.queue_entries[4].token, "saved token")
        self.book.batch_update.assert_not_called()
        self.reader.save_queue()
        self.book.batch_update.assert_called_once()
        self.assertEqual(self.queue.col_count, len(QUEUE_COLUMNS))
        self.assertEqual(self.queue.get_all_values.return_value[0], [QUEUE_MARKER, 0, 4])
        self.assertEqual(self.queue.get_all_values.return_value[1], QUEUE_COLUMNS)
        reconciled = next(
            entry for entry in self.reader._queue.entries.values() if entry.row_num == 2
        )
        self.assertEqual(reconciled.attempts, 2)
        self.assertEqual(reconciled.state, "published")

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
