"""Versioned submission metadata in a dedicated tab of the form spreadsheet."""

import secrets
from collections.abc import Iterable, Sequence
from dataclasses import astuple, dataclass, field, fields
from datetime import datetime
from typing import Self

import gspread
from gspread.utils import ValueRenderOption

QUEUE_TAB = "QC Queue"
QUEUE_MARKER = "qc-queue-v1"
STATES = {"pending", "ready", "review", "skipped", "publishing", "published", "retry", "uncertain"}


@dataclass
class QueueEntry:
    row_num: int
    submitted_at: str = field(repr=False)
    state: str = "pending"
    attempts: int = 0
    evaluated_at: str = field(default="", repr=False)
    score: float | None = None
    category: str = ""
    token: str = field(default="", repr=False)


QUEUE_COLUMNS = [column.name for column in fields(QueueEntry)]


def _integer(value, minimum: int = 0) -> int:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < minimum:
        raise ValueError("Invalid queue integer")
    return value


def _records(rows: Iterable[Sequence]) -> dict[int, QueueEntry]:
    entries = {}
    try:
        for row in rows:
            if not 4 <= len(row) <= len(QUEUE_COLUMNS):
                raise ValueError
            entry = QueueEntry(*row)
            entry.row_num = _integer(entry.row_num, 2)
            entry.attempts = _integer(entry.attempts)
            if entry.state not in STATES or entry.row_num in entries:
                raise ValueError
            for stamp in (entry.submitted_at, entry.evaluated_at):
                if stamp != "" and datetime.fromisoformat(stamp).tzinfo is None:
                    raise ValueError
            if not isinstance(entry.category, str) or not isinstance(entry.token, str):
                raise ValueError
            if entry.score in ("", None):
                entry.score = None
            elif isinstance(entry.score, bool):
                raise ValueError
            else:
                entry.score = float(entry.score)
                if not 0 <= entry.score <= 100:
                    raise ValueError
            entries[entry.row_num] = entry
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Invalid or duplicate queue record") from None
    return entries


def _cell(value) -> dict:
    if value is None:
        return {}
    kind = "stringValue" if isinstance(value, str) else "numberValue"
    return {"userEnteredValue": {kind: value}}


def _updates(sheet_id: int, writes: dict[int, Sequence]) -> list[dict]:
    """Group adjacent rows without filling gaps between edits."""
    requests = []
    start = 0
    block = []
    for index, row in sorted(writes.items()):
        if not block or index != start + len(block):
            start, block = index, []
            update = {
                "start": {"sheetId": sheet_id, "rowIndex": start, "columnIndex": 0},
                "rows": block,
                "fields": "userEnteredValue",
            }
            requests.append({"updateCells": update})
        block.append({"values": [_cell(value) for value in row]})
    return requests


@dataclass(repr=False)
class QueueTab:
    _book: gspread.Spreadsheet
    _form_id: int
    first_row: int
    _sheet_id: int | None = None
    _capacity: int = 0
    entries: dict[int, QueueEntry] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._positions = {number: index for index, number in enumerate(self.entries, 2)}

    @classmethod
    def load(cls, book: gspread.Spreadsheet, form_id: int, first_row: int) -> Self:
        form_id = _integer(form_id)
        try:
            tab = book.worksheet(QUEUE_TAB)
        except gspread.WorksheetNotFound:
            return cls(book, form_id, _integer(first_row, 2))

        sheet_id = _integer(tab.id)
        if sheet_id == form_id:
            raise ValueError("Queue overlaps the form worksheet")
        rows = tab.get_all_values(value_render_option=ValueRenderOption.formula)
        if (
            len(rows) < 2
            or len(rows[0]) < 3
            or rows[0][0] != QUEUE_MARKER
            or _integer(rows[0][1]) != form_id
            or any(value != "" for value in rows[0][3:])
            or rows[1] != QUEUE_COLUMNS
        ):
            raise ValueError("Unrecognized queue worksheet")
        return cls(
            book, form_id, _integer(rows[0][2], 2), sheet_id, tab.row_count, _records(rows[2:])
        )

    def save(self, entries: list[QueueEntry], *, extra_requests: list[dict] | None = None) -> None:
        """Commit only the supplied rows and related form edits in one batch."""
        changes = _records(astuple(entry) for entry in entries)
        positions = {}
        writes: dict[int, Sequence] = {}
        required = len(self._positions) + 2
        requests = []
        sheet_id = self._sheet_id
        capacity = self._capacity
        if sheet_id is None:
            sheet_id = secrets.randbelow(2**31 - 1)
            if sheet_id >= self._form_id:
                sheet_id += 1
            capacity = max(100, 2 + len(changes))
            properties = {
                "sheetId": sheet_id,
                "title": QUEUE_TAB,
                "gridProperties": {"rowCount": capacity, "columnCount": len(QUEUE_COLUMNS)},
            }
            requests.append({"addSheet": {"properties": properties}})
            writes[0] = [QUEUE_MARKER, self._form_id, self.first_row]
            writes[1] = QUEUE_COLUMNS
        for number, entry in changes.items():
            index = self._positions.get(number)
            if index is None:
                positions[number] = index = required
                required += 1
            writes[index] = astuple(entry)

        if required > capacity:
            growth = {"sheetId": sheet_id, "dimension": "ROWS", "length": required - capacity}
            requests.append({"appendDimension": growth})
            capacity = required

        requests.extend(_updates(sheet_id, writes))
        requests.extend(extra_requests or [])
        if requests:
            self._book.batch_update({"requests": requests})
            self._sheet_id = sheet_id
            self._capacity = capacity
            self._positions.update(positions)
            self.entries.update(changes)
