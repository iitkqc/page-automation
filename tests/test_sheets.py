import base64
import os
import traceback
import unittest
from unittest.mock import patch

import gspread

from iitkqc.integrations.sheets import SubmissionSheet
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
        book = self.reader.client.open_by_url.return_value
        self.form = book.get_worksheet.return_value
        self.header = ["Timestamp", "Your Confession", "Status", "Post", "8", "token"]
        self.form.row_values.return_value = self.header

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
        self.reader.record_post(Confession("a", 23, "test", count=1))
        self.form.batch_update.assert_called_once_with(
            [
                {"range": "D1", "values": [[1]]},
                {"range": "C23", "values": [[1]]},
            ]
        )

    def test_missing_metadata_does_not_repurpose_the_priority_column(self):
        self.form.row_values.return_value = [*self.header[:4], "", "token"]
        self.assertEqual(self.reader.get_count(), 0)
        self.form.row_values.return_value = [*self.header[:3], "8", "Post"]
        self.assertEqual(self.reader.get_instagram_access_token(), "")
        self.reader.set_instagram_access_token("updated")
        self.form.batch_update.assert_called_once_with([{"range": "F1", "values": [["updated"]]}])

    def test_success_updates_count_status_and_priority_together_and_rereads_count(self):
        self.form.row_values.side_effect = [
            self.header,
            self.header,
            [*self.header[:4], "9", "token"],
        ]
        post = Confession("a", 27, "test", force_post=True, count=self.reader.get_count() + 1)
        self.reader.record_post(post)
        self.form.batch_update.assert_called_once_with(
            [
                {"range": "E1", "values": [[9]]},
                {"range": "C27", "values": [[1]]},
                {"range": "D27", "values": [[""]]},
            ]
        )
        self.assertEqual(self.reader.get_count(), 9)
        self.reader.client.open_by_url.assert_called_once_with("offline")

    def test_skipped_rows_only_update_status(self):
        self.reader.mark_skipped([])
        self.form.row_values.assert_not_called()
        self.reader.mark_skipped([5, 23])
        self.form.batch_update.assert_called_once_with(
            [
                {"range": "C5", "values": [[0]]},
                {"range": "C23", "values": [[0]]},
            ]
        )

    def test_invalid_rows_and_missing_post_number_cannot_modify_header(self):
        with self.assertRaises(ValueError):
            self.reader.mark_skipped([1, 4])
        with self.assertRaises(ValueError):
            self.reader.record_post(Confession("a", 1, "test", count=9))
        with self.assertRaises(ValueError):
            self.reader.record_post(Confession("a", 2, "test"))
        self.form.batch_update.assert_not_called()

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
        self.form.get_all_values.side_effect = OSError("private detail")
        self.form.batch_update.side_effect = OSError("private detail")
        with patch("builtins.print") as output:
            with self.assertRaisesRegex(RuntimeError, "submissions") as failure:
                self.reader.pending_submissions()
            self.assertNotIn(
                "private detail", "".join(traceback.format_exception(failure.exception))
            )
            with self.assertRaisesRegex(RuntimeError, "published post"):
                self.reader.record_post(Confession("a", 2, "test", count=9))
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
