import json
import unittest
from dataclasses import replace
from unittest.mock import Mock

import gspread
from gspread.utils import ValueRenderOption

from iitkqc.integrations.queue_tab import QueueEntry, QueueTab

STAMP = "2026-12-19T09:45:03+05:30"
META = ["qc-queue-v1", 0, 15]
LEGACY_COLUMNS = [
    "row_num",
    "submitted_at",
    "state",
    "attempts",
    "evaluated_at",
    "score",
    "category",
    "token",
]
COLUMNS = [
    *LEGACY_COLUMNS,
    "decision",
    "ratings",
    "media_id",
    "published_at",
    "content_key",
    "duplicate_of",
    "source_key",
]
RATINGS = {
    "sendability": 4,
    "relatability": 3,
    "storytelling": 2,
    "emotional_impact": 1,
    "iitk_specificity": 0,
}
FORM_EDIT = {
    "updateCells": {
        "start": {"sheetId": 0, "rowIndex": 8, "columnIndex": 2},
        "rows": [{"values": [{"userEnteredValue": {"numberValue": 1}}]}],
        "fields": "userEnteredValue",
    }
}


def values(update: dict) -> list[list]:
    return [
        [next(iter(cell.get("userEnteredValue", {}).values()), "") for cell in row["values"]]
        for row in update["rows"]
    ]


class QueueTabTests(unittest.TestCase):
    def setUp(self):
        self.book = Mock(spec=gspread.Spreadsheet)
        self.tab = self.book.worksheet.return_value
        self.tab.id = 7
        self.tab.row_count = 100
        self.tab.col_count = len(COLUMNS)

    def requests(self):
        return self.book.batch_update.call_args.args[0]["requests"]

    def new_queue(self):
        self.book.worksheet.side_effect = gspread.WorksheetNotFound
        return QueueTab.load(self.book, form_id=0, first_row=15)

    def test_creation_waits_for_save_and_persists_boundary_even_if_empty(self):
        queue = self.new_queue()
        self.book.worksheet.assert_called_once_with("QC Queue")
        self.book.batch_update.assert_not_called()
        queue.save([])
        add, write = self.requests()
        props = add["addSheet"]["properties"]
        self.assertEqual(props["title"], "QC Queue")
        self.assertNotEqual(props["sheetId"], 0)
        self.assertEqual(props["gridProperties"]["columnCount"], len(COLUMNS))
        update = write["updateCells"]
        self.assertEqual(
            update["start"], {"sheetId": props["sheetId"], "rowIndex": 0, "columnIndex": 0}
        )
        self.assertEqual(update["fields"], "userEnteredValue")
        self.assertEqual(values(update), [META, COLUMNS])
        queue.save([])
        self.book.batch_update.assert_called_once()
        queue.save([QueueEntry(19, "")])
        [write] = self.requests()
        self.assertEqual(write["updateCells"]["start"]["sheetId"], props["sheetId"])
        self.assertEqual(write["updateCells"]["start"]["rowIndex"], 2)

    def test_atomic_creation_and_round_trip_store_only_metadata_as_literal_values(self):
        queue = self.new_queue()
        ready = QueueEntry(
            17,
            STAMP,
            "ready",
            2,
            STAMP,
            88.75,
            "campus_life",
            '=literal."text"',
            decision="ready",
            ratings=json.dumps(RATINGS),
            media_id="media-17",
            published_at=STAMP,
            content_key="a" * 64,
            duplicate_of=5,
        )
        manual = QueueEntry(5, "")
        queue.save([ready, manual], extra_requests=[FORM_EDIT])
        self.book.batch_update.assert_called_once()
        add, write, status = self.requests()
        self.assertEqual(status, FORM_EDIT)
        update = write["updateCells"]
        cells = update["rows"][2]["values"]
        self.assertEqual(cells[0]["userEnteredValue"], {"numberValue": 17})
        self.assertEqual(cells[5]["userEnteredValue"], {"numberValue": 88.75})
        self.assertEqual(cells[7]["userEnteredValue"], {"stringValue": ready.token})
        self.assertEqual(cells[9]["userEnteredValue"], {"stringValue": ready.ratings})
        self.assertEqual(cells[13]["userEnteredValue"], {"numberValue": 5})
        self.assertNotIn(ready.token, repr(ready))
        self.assertNotIn(STAMP, repr(ready))
        self.book.worksheet.side_effect = None
        self.tab.id = add["addSheet"]["properties"]["sheetId"]
        rows = values(update)
        rows[0].extend([""] * 5)
        self.tab.get_all_values.return_value = rows
        loaded = QueueTab.load(self.book, 0, 99)
        self.tab.get_all_values.assert_called_once_with(
            value_render_option=ValueRenderOption.formula
        )
        self.assertEqual(loaded.first_row, 15)
        self.assertEqual(loaded.entries, {17: ready, 5: manual})

    def test_update_uses_physical_rows_and_extends_grid_without_rewriting_neighbors(self):
        self.tab.get_all_values.return_value = [
            ["qc-queue-v1", "0", "15"],
            COLUMNS,
            ["21", STAMP, "retry", "2", STAMP, "0"],
            [18, "", "review", 0],
            [19.0, STAMP, "ready", 0, STAMP, 100],
        ]
        self.tab.row_count = 5
        queue = QueueTab.load(self.book, 0, 30)
        self.assertEqual(queue.entries[21].score, 0)
        self.assertEqual(queue.entries[19].score, 100)
        first = QueueEntry(21, STAMP, "uncertain", 3)
        last = QueueEntry(19, STAMP, "published", 1)
        new = QueueEntry(23, STAMP)
        queue.save([last, new, first], extra_requests=[FORM_EDIT])
        grow, a, b, status = self.requests()
        self.assertEqual(
            grow, {"appendDimension": {"sheetId": 7, "dimension": "ROWS", "length": 1}}
        )
        self.assertEqual(status, FORM_EDIT)
        self.assertEqual(a["updateCells"]["start"], {"sheetId": 7, "rowIndex": 2, "columnIndex": 0})
        self.assertEqual(values(a["updateCells"]), [[21, STAMP, "uncertain", 3, *[""] * 9, 0, ""]])
        self.assertEqual(b["updateCells"]["start"]["rowIndex"], 4)
        self.assertEqual([row[0] for row in values(b["updateCells"])], [19, 23])
        self.assertEqual(queue.entries[18].state, "review")
        new.state = "publishing"
        queue.save([new])
        [write] = self.requests()
        self.assertEqual(write["updateCells"]["start"]["rowIndex"], 5)
        queue.save([], extra_requests=[FORM_EDIT])
        self.assertEqual(self.requests(), [FORM_EDIT])

    def test_existing_tab_with_zero_id_keeps_positions_across_edits(self):
        self.tab.id = 0
        self.tab.get_all_values.return_value = [
            ["qc-queue-v1", 7, 2],
            COLUMNS,
            [9, "", "ready", 1],
            [2, "", "review", 0],
        ]
        queue = QueueTab.load(self.book, 7, 50)
        entry = queue.entries.pop(9)
        entry.state = "retry"
        queue.entries[9] = entry
        queue.save([entry])
        [write] = self.requests()
        update = write["updateCells"]
        self.assertEqual(update["start"], {"sheetId": 0, "rowIndex": 2, "columnIndex": 0})
        self.assertEqual(values(update)[0][:4], [9, "", "retry", 1])

    def test_rejects_unrelated_or_malformed_tabs_and_duplicates_before_writing(self):
        self.tab.id = 0
        with self.assertRaises(ValueError):
            QueueTab.load(self.book, 0, 2)
        self.tab.get_all_values.assert_not_called()
        self.tab.id = 7
        record = [19, STAMP, "ready", 1]
        for rows in (
            [],
            [META],
            [[], COLUMNS],
            [["unknown", 0, 15], COLUMNS],
            [["qc-queue-v1", 4, 15], COLUMNS],
            [[*META, "private"], COLUMNS],
            [META, COLUMNS[::-1]],
            [META, [*COLUMNS, "private"]],
            [META, COLUMNS, record, ["19", STAMP, "retry", 2]],
            [META, COLUMNS, [], record],
            [META, COLUMNS, [*record, *[""] * 12]],
            [META, LEGACY_COLUMNS, [*record, "", "", "", "", "private"]],
            [META, COLUMNS[:10]],
            [META, [*LEGACY_COLUMNS, ""]],
        ):
            with self.subTest(rows=rows):
                self.tab.get_all_values.return_value = rows
                with self.assertRaises(ValueError):
                    QueueTab.load(self.book, 0, 2)
        self.book.batch_update.assert_not_called()

    def test_rejects_invalid_boundaries_on_first_use_and_reload(self):
        for boundary in (1, 2.5, True, "", "=2", "private"):
            with self.subTest(boundary=boundary):
                self.book.worksheet.side_effect = gspread.WorksheetNotFound
                with self.assertRaises(ValueError):
                    QueueTab.load(self.book, 0, boundary)
                self.book.worksheet.side_effect = None
                self.tab.get_all_values.return_value = [["qc-queue-v1", 0, boundary], COLUMNS]
                with self.assertRaises(ValueError):
                    QueueTab.load(self.book, 0, 2)
        self.book.batch_update.assert_not_called()

    def test_bad_records_abort_entire_batch_without_exposing_cell_values(self):
        record = [19, STAMP, "ready", 1, STAMP, 90, "", ""]
        queue = self.new_queue()
        self.book.worksheet.side_effect = None
        for column, bad_values in enumerate(
            (
                [1, 2.1, "=19"],
                ["private", "2026-12-19"],
                ["unknown"],
                [-1, False],
                ["private"],
                [-1, 101, True, "nan", "private"],
                [3],
                [4],
            )
        ):
            for value in bad_values:
                with self.subTest(column=column, value=value):
                    row = record.copy()
                    row[column] = value
                    self.tab.get_all_values.return_value = [META, COLUMNS, row]
                    with self.assertRaises(ValueError) as failed:
                        QueueTab.load(self.book, 0, 2)
                    self.assertNotIn("private", str(failed.exception))
                    with self.assertRaises(ValueError):
                        queue.save([QueueEntry(*row)], extra_requests=[FORM_EDIT])
        with self.assertRaises(ValueError):
            queue.save([QueueEntry(*record), QueueEntry(*record)])
        self.book.batch_update.assert_not_called()

    def test_failed_writes_do_not_commit_creation_positions_or_grid_growth_in_memory(self):
        queue = self.new_queue()
        self.book.batch_update.side_effect = [OSError, None, OSError, None]
        row = QueueEntry(19, STAMP)
        with self.assertRaises(OSError):
            queue.save([row])
        self.assertEqual(queue.entries, {})
        queue.save([row])
        self.assertIn("addSheet", self.requests()[0])
        self.book.worksheet.side_effect = None
        self.tab.row_count = 3
        self.tab.get_all_values.return_value = [META, COLUMNS, [19, STAMP, "pending", 0]]
        queue = QueueTab.load(self.book, 0, 2)
        changes = [QueueEntry(19, STAMP, "skipped"), QueueEntry(24, STAMP)]
        with self.assertRaises(OSError):
            queue.save(changes)
        self.assertEqual(queue.entries, {19: row})
        failed = self.requests()
        queue.save(changes)
        self.assertEqual(self.requests(), failed)
        self.assertEqual(queue.entries, {19: changes[0], 24: changes[1]})

    def test_legacy_migration_only_extends_columns_and_header_on_next_save(self):
        original = [
            [19, STAMP, "publishing", 3, STAMP, 85, "campus_life", "reserved"],
            [23, "", "uncertain", 2],
            [27, STAMP, "published", 1],
        ]
        self.tab.get_all_values.return_value = [META, LEGACY_COLUMNS, *original]
        self.tab.col_count = len(LEGACY_COLUMNS)
        queue = QueueTab.load(self.book, 0, 99)
        self.book.batch_update.assert_not_called()
        self.assertEqual(queue.first_row, 15)
        expected = {row[0]: QueueEntry(*row) for row in original}
        self.assertEqual(queue.entries, expected)

        queue.save([])
        growth, header = self.requests()
        self.assertEqual(
            growth, {"appendDimension": {"sheetId": 7, "dimension": "COLUMNS", "length": 7}}
        )
        self.assertEqual(header["updateCells"]["start"]["rowIndex"], 1)
        self.assertEqual(values(header["updateCells"]), [COLUMNS])
        self.assertEqual(queue.entries, expected)
        queue.save([])
        self.book.batch_update.assert_called_once()

        # Sheets pads untouched legacy records to the new header's width.
        self.tab.col_count = len(COLUMNS)
        self.tab.get_all_values.return_value = [
            META,
            COLUMNS,
            *[row + [""] * (len(COLUMNS) - len(row)) for row in original],
        ]
        loaded = QueueTab.load(self.book, 0, 99)
        self.assertEqual(loaded.first_row, 15)
        self.assertEqual(loaded.entries, expected)

    def test_legacy_migration_batches_receipt_and_form_edit_without_shrinking_grid(self):
        self.tab.col_count = 26
        self.tab.get_all_values.return_value = [
            META,
            LEGACY_COLUMNS,
            [19, STAMP, "publishing", 3],
            [23, STAMP, "uncertain", 1],
        ]
        queue = QueueTab.load(self.book, 0, 30)
        receipt = replace(
            queue.entries[19],
            state="published",
            decision="published",
            media_id="179001",
            published_at=STAMP,
            content_key="b" * 64,
        )
        queue.save([receipt], extra_requests=[FORM_EDIT])
        self.book.batch_update.assert_called_once()
        write, status = self.requests()
        self.assertEqual(status, FORM_EDIT)
        self.assertEqual(write["updateCells"]["start"]["rowIndex"], 1)
        header, stored = values(write["updateCells"])
        self.assertEqual(header, COLUMNS)
        self.assertEqual(stored[8:13], ["published", "", "179001", STAMP, "b" * 64])
        self.assertEqual(queue.entries[23].state, "uncertain")
        self.assertEqual(queue.first_row, 15)

    def test_failed_legacy_migration_retries_identical_batch_without_committing_locally(self):
        self.tab.col_count = len(LEGACY_COLUMNS)
        self.tab.get_all_values.return_value = [META, LEGACY_COLUMNS, [19, STAMP, "publishing", 2]]
        queue = QueueTab.load(self.book, 0, 99)
        previous = queue.entries.copy()
        updated = replace(queue.entries[19], state="published", decision="published")
        self.book.batch_update.side_effect = [OSError, None]
        with self.assertRaises(OSError):
            queue.save([updated], extra_requests=[FORM_EDIT])
        failed = self.requests()
        self.assertEqual(queue.entries, previous)
        self.assertEqual(queue.first_row, 15)
        queue.save([updated], extra_requests=[FORM_EDIT])
        self.assertEqual(self.requests(), failed)
        self.assertEqual(queue.entries[19], updated)

    def test_invalid_receipt_or_ratings_aborts_before_any_form_write(self):
        queue = self.new_queue()
        self.book.worksheet.side_effect = None
        base = QueueEntry(19, STAMP)
        bad_ratings = [
            "private source text",
            "{}",
            "[]",
            "null",
            json.dumps({**RATINGS, "id": 1}),
            json.dumps({key: value for key, value in RATINGS.items() if key != "sendability"}),
            *[json.dumps({**RATINGS, "sendability": value}) for value in (-1, 5, True, 1.0, "3")],
            '{"sendability":0,' + json.dumps(RATINGS)[1:],
        ]
        for field, bad_values in (
            ("decision", [3, "private source text", "=published", "Published", "x" * 65]),
            ("ratings", [3, *bad_ratings]),
            ("media_id", [3, "private source text", "=123", "x" * 129]),
            ("published_at", [3, "private source text", "2026-12-19T12:00:00"]),
            ("content_key", [3, "private source text", "a" * 63, "g" * 64, "A" * 64]),
            ("duplicate_of", [-1, 1, 19, True, 2.5, "private source text"]),
        ):
            for value in bad_values:
                with self.subTest(field=field, value=value):
                    entry = replace(base, **{field: value})
                    with self.assertRaisesRegex(ValueError, "Invalid or duplicate") as failure:
                        queue.save([entry], extra_requests=[FORM_EDIT])
                    self.assertNotIn("private source text", str(failure.exception))
        self.book.batch_update.assert_not_called()
