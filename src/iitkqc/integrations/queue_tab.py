"""Versioned submission metadata in a dedicated tab of the form spreadsheet."""

import json
import re
import secrets
from collections.abc import Iterable, Sequence
from dataclasses import astuple, dataclass, field, fields
from datetime import datetime
from typing import Self

import gspread
from gspread.utils import ValueRenderOption

from iitkqc.models import ConfessionScore

QUEUE_TAB = "QC Queue"
QUEUE_MARKER = "qc-queue-v1"
STATES = {
    "historical",
    "pending",
    "ready",
    "review",
    "skipped",
    "publishing",
    "published",
    "retry",
    "uncertain",
}
LEGACY_QUEUE_COLUMNS = [
    "row_num",
    "submitted_at",
    "state",
    "attempts",
    "evaluated_at",
    "score",
    "category",
    "token",
]
RATING_FIELDS = set(ConfessionScore.model_fields) - {"id"}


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
    decision: str = ""
    ratings: str = field(default="", repr=False)
    media_id: str = field(default="", repr=False)
    published_at: str = field(default="", repr=False)
    content_key: str = field(default="", repr=False)
    duplicate_of: int = 0
    source_key: str = field(default="", repr=False)

    @property
    def storage_key(self) -> str | int:
        return self.source_key or self.row_num


QUEUE_COLUMNS = [column.name for column in fields(QueueEntry)]
ROW_NUMBER_COLUMNS = QUEUE_COLUMNS[:-1]


def _integer(value, minimum: int = 0) -> int:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < minimum:
        raise ValueError("Invalid queue integer")
    return value


def _rating_object(pairs: list[tuple[str, object]]) -> dict:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _records(
    rows: Iterable[Sequence], column_count: int = len(QUEUE_COLUMNS)
) -> dict[str | int, QueueEntry]:
    entries = {}
    try:
        for row in rows:
            if not 4 <= len(row) <= column_count:
                raise ValueError
            entry = QueueEntry(*row)
            entry.row_num = _integer(entry.row_num, 2)
            entry.attempts = _integer(entry.attempts)
            if entry.state not in STATES or entry.storage_key in entries:
                raise ValueError
            for stamp in (entry.submitted_at, entry.evaluated_at, entry.published_at):
                if not isinstance(stamp, str):
                    raise ValueError
                if stamp != "" and datetime.fromisoformat(stamp).tzinfo is None:
                    raise ValueError
            if not isinstance(entry.category, str) or not isinstance(entry.token, str):
                raise ValueError
            for value, pattern in (
                (entry.decision, r"[a-z][a-z0-9_]{0,63}"),
                (entry.media_id, r"[A-Za-z0-9_-]{1,128}"),
                (entry.content_key, r"[0-9a-f]{64}"),
                (entry.source_key, r"[0-9a-f]{64}"),
            ):
                if not isinstance(value, str) or (value and not re.fullmatch(pattern, value)):
                    raise ValueError
            if not isinstance(entry.ratings, str) or len(entry.ratings) > 1024:
                raise ValueError
            if entry.ratings:
                ratings = json.loads(entry.ratings, object_pairs_hook=_rating_object)
                if (
                    not isinstance(ratings, dict)
                    or ratings.keys() != RATING_FIELDS
                    or any(
                        type(value) is not int or not 0 <= value <= 4 for value in ratings.values()
                    )
                ):
                    raise ValueError
            entry.duplicate_of = _integer(0 if entry.duplicate_of == "" else entry.duplicate_of)
            if entry.duplicate_of in (1, entry.row_num):
                raise ValueError
            if entry.score in ("", None):
                entry.score = None
            elif isinstance(entry.score, bool):
                raise ValueError
            else:
                entry.score = float(entry.score)
                if not 0 <= entry.score <= 100:
                    raise ValueError
            entries[entry.storage_key] = entry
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
    entries: dict[str | int, QueueEntry] = field(default_factory=dict)
    _column_capacity: int = 0
    _legacy: bool = False

    @property
    def needs_identity_migration(self) -> bool:
        return self._sheet_id is None or self._legacy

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
            or rows[1] not in (LEGACY_QUEUE_COLUMNS, ROW_NUMBER_COLUMNS, QUEUE_COLUMNS)
        ):
            raise ValueError("Unrecognized queue worksheet")
        return cls(
            book,
            form_id,
            _integer(rows[0][2], 2),
            sheet_id,
            tab.row_count,
            _records(rows[2:], len(rows[1])),
            _integer(tab.col_count, len(rows[1])),
            rows[1] != QUEUE_COLUMNS,
        )

    def save(
        self,
        entries: list[QueueEntry],
        *,
        extra_requests: list[dict] | None = None,
        migrated_keys: dict[str, int] | None = None,
    ) -> None:
        """Commit only the supplied rows and related form edits in one batch."""
        changes = _records(astuple(entry) for entry in entries)
        migrated_keys = migrated_keys or {}
        positions = {}
        writes: dict[int, Sequence] = {}
        required = len(self._positions) + 2
        requests = []
        sheet_id = self._sheet_id
        capacity = self._capacity
        column_capacity = self._column_capacity
        if sheet_id is None:
            sheet_id = secrets.randbelow(2**31 - 1)
            if sheet_id >= self._form_id:
                sheet_id += 1
            capacity = max(100, 2 + len(changes))
            column_capacity = len(QUEUE_COLUMNS)
            properties = {
                "sheetId": sheet_id,
                "title": QUEUE_TAB,
                "gridProperties": {"rowCount": capacity, "columnCount": len(QUEUE_COLUMNS)},
            }
            requests.append({"addSheet": {"properties": properties}})
            writes[0] = [QUEUE_MARKER, self._form_id, self.first_row]
            writes[1] = QUEUE_COLUMNS
        elif self._legacy:
            writes[1] = QUEUE_COLUMNS
        for key, entry in changes.items():
            previous_key = migrated_keys.get(key, key)
            index = self._positions.get(previous_key)
            if index is None:
                index = required
                required += 1
            positions[key] = index
            writes[index] = astuple(entry)

        if required > capacity:
            growth = {"sheetId": sheet_id, "dimension": "ROWS", "length": required - capacity}
            requests.append({"appendDimension": growth})
            capacity = required

        if column_capacity < len(QUEUE_COLUMNS):
            growth = {
                "sheetId": sheet_id,
                "dimension": "COLUMNS",
                "length": len(QUEUE_COLUMNS) - column_capacity,
            }
            requests.append({"appendDimension": growth})
            column_capacity = len(QUEUE_COLUMNS)

        requests.extend(_updates(sheet_id, writes))
        requests.extend(extra_requests or [])
        if requests:
            self._book.batch_update({"requests": requests})
            self._sheet_id = sheet_id
            self._capacity = capacity
            self._column_capacity = column_capacity
            self._legacy = False
            for key, previous_key in migrated_keys.items():
                if key in changes:
                    self._positions.pop(previous_key, None)
                    self.entries.pop(previous_key, None)
            self._positions.update(positions)
            self.entries.update(changes)
