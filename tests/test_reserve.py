import unittest
from unittest.mock import Mock

from gspread import Spreadsheet, Worksheet, WorksheetNotFound
from gspread.utils import ValueRenderOption

from iitkqc.editorial.duplicates import content_key
from iitkqc.integrations.reserve import RESERVE_HEADERS, RESERVE_TAB, stage_reserve

STAMP = "2026-12-24T08:00:00+05:30"
TEXT = "A sample submission with enough characters to pass the reserve length check."


class ReserveTests(unittest.TestCase):
    def setUp(self):
        self.book = Mock(spec=Spreadsheet)
        self.form = Mock(spec=Worksheet, id=0)
        self.reserve = Mock(spec=Worksheet, id=7)
        self.book.worksheet.return_value = self.reserve

    def rows(self, *rows):
        self.reserve.get_all_values.return_value = [list(RESERVE_HEADERS), *rows]

    def test_first_eligible_row_appends_two_literal_cells_and_marks_queued_in_one_batch(self):
        literal = f"={TEXT}\n"
        self.rows(
            [STAMP, TEXT, "Ready"],
            [],
            [STAMP, literal, "ready"],
            [STAMP, TEXT, "ready"],
        )

        self.assertTrue(stage_reserve(self.book, self.form, set()))

        self.book.worksheet.assert_called_once_with(RESERVE_TAB)
        self.reserve.get_all_values.assert_called_once_with(
            value_render_option=ValueRenderOption.formula
        )
        self.book.batch_update.assert_called_once_with(
            {
                "requests": [
                    {
                        "appendCells": {
                            "sheetId": 0,
                            "fields": "userEnteredValue",
                            "rows": [
                                {
                                    "values": [
                                        {"userEnteredValue": {"stringValue": STAMP}},
                                        {"userEnteredValue": {"stringValue": literal}},
                                    ]
                                }
                            ],
                        }
                    },
                    {
                        "updateCells": {
                            "start": {"sheetId": 7, "rowIndex": 3, "columnIndex": 2},
                            "fields": "userEnteredValue",
                            "rows": [{"values": [{"userEnteredValue": {"stringValue": "queued"}}]}],
                        }
                    },
                ]
            }
        )
        self.assertEqual(self.form.mock_calls, [])

    def test_blocked_normalized_key_is_skipped_and_numeric_timestamp_is_preserved(self):
        serial = 46380.5
        distinct = "x" * 60
        self.rows([STAMP, TEXT.upper() + "!", "ready"], [serial, distinct, "ready"])

        self.assertTrue(stage_reserve(self.book, self.form, {content_key(TEXT)}))

        append, mark = self.book.batch_update.call_args.args[0]["requests"]
        self.assertEqual(
            append["appendCells"]["rows"][0]["values"],
            [
                {"userEnteredValue": {"numberValue": serial}},
                {"userEnteredValue": {"stringValue": distinct}},
            ],
        )
        self.assertEqual(mark["updateCells"]["start"]["rowIndex"], 2)

    def test_no_eligible_rows_means_no_write(self):
        self.rows(
            [STAMP, "x" * 59 + "  ", "ready"],
            ["  ", TEXT, "ready"],
            [STAMP, " " * 70, "ready"],
            [STAMP, "!" * 70, "ready"],
            [STAMP, TEXT, "queued"],
            [STAMP, TEXT, '="ready"'],
            [STAMP, TEXT],
            [STAMP, TEXT, "ready"],
        )

        self.assertFalse(stage_reserve(self.book, self.form, {content_key(TEXT)}))

        self.book.batch_update.assert_not_called()
        self.assertEqual(self.form.mock_calls, [])

    def test_keeps_the_last_distinct_item_for_a_drought(self):
        self.rows([STAMP, TEXT, "ready"], [STAMP, TEXT.upper() + "!", "ready"])
        self.assertFalse(stage_reserve(self.book, self.form, set(), keep_one=True))
        self.book.batch_update.assert_not_called()

        self.rows([STAMP, TEXT, "ready"], [STAMP, TEXT + " Second case.", "ready"])
        self.assertTrue(stage_reserve(self.book, self.form, set(), keep_one=True))
        self.assertEqual(
            self.book.batch_update.call_args.args[0]["requests"][1]["updateCells"]["start"][
                "rowIndex"
            ],
            1,
        )

    def test_missing_reserve_means_no_write(self):
        self.book.worksheet.side_effect = WorksheetNotFound

        self.assertFalse(stage_reserve(self.book, self.form, set()))

        self.book.batch_update.assert_not_called()

    def test_malformed_or_empty_reserve_means_no_write(self):
        for rows in (
            [],
            [["Timestamp", "Confession", "Status"], [STAMP, TEXT, "ready"]],
            [[*RESERVE_HEADERS, "Extra"], [STAMP, TEXT, "ready"]],
        ):
            with self.subTest(rows=rows):
                self.reserve.get_all_values.return_value = rows
                self.assertFalse(stage_reserve(self.book, self.form, set()))

        self.book.batch_update.assert_not_called()

    def test_reserve_cannot_overlap_form(self):
        self.book.worksheet.return_value = self.form

        self.assertFalse(stage_reserve(self.book, self.form, set()))

        self.form.get_all_values.assert_not_called()
        self.book.batch_update.assert_not_called()

    def test_failed_batch_propagates_without_retry_or_independent_writes(self):
        self.rows([STAMP, TEXT, "ready"])
        self.book.batch_update.side_effect = OSError("batch failed")

        with self.assertRaises(OSError):
            stage_reserve(self.book, self.form, set())

        self.book.batch_update.assert_called_once()
        self.assertEqual(self.form.mock_calls, [])
        self.assertEqual(len(self.reserve.mock_calls), 1)
