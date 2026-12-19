import unittest
from unittest.mock import Mock

import gspread
from gspread.utils import ValueRenderOption

from iitkqc.integrations.queue_tab import QueueEntry, QueueTab

STAMP = "2026-12-19T09:45:03+05:30"
META = ["qc-queue-v1", 0, 15]
COLUMNS = [
    "row_num",
    "submitted_at",
    "state",
    "attempts",
    "evaluated_at",
    "score",
    "category",
    "token",
]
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
        ready = QueueEntry(17, STAMP, "ready", 2, STAMP, 88.75, "campus_life", '=literal."text"')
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
        self.assertEqual(values(a["updateCells"]), [[21, STAMP, "uncertain", 3, "", "", "", ""]])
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
            [META, COLUMNS, [*record, "", "", "", "", "private"]],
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
