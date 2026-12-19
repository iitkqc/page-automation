import base64
import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cached_property
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import gspread
from gspread.utils import ValueRenderOption, rowcol_to_a1

from iitkqc.editorial.diversity import HISTORY_SIZE, IST
from iitkqc.editorial.topics import IITK_CONTENT_CATEGORIES
from iitkqc.integrations.queue_tab import QueueEntry, QueueTab
from iitkqc.models import Confession

HISTORY_TAB = "QC feed history"
HISTORY_MARKER = "qc-feed-v1"
MANUAL_HEADERS = {"post", "manual post", "force post", "priority post", "bypass ai"}
FORM_HEADERS = {
    "timestamp",
    "your confession",
    "confession",
    "confession text",
    "status",
    *MANUAL_HEADERS,
}


@contextmanager
def _sheet_operation(action: str):
    try:
        yield
    except Exception as exc:
        raise RuntimeError(f"Google Sheets failed to {action} ({type(exc).__name__}).") from None


def _value(row: list[str], column: int | None) -> str:
    if column is None or column > len(row):
        return ""
    return row[column - 1] or ""


def _update(row: int, column: int, value: int | str) -> dict:
    return {"range": rowcol_to_a1(row, column), "values": [[value]]}


def _cell(sheet_id: int, row: int, column: int, value: int | str) -> dict:
    kind = "numberValue" if isinstance(value, int) else "stringValue"
    return {
        "updateCells": {
            "start": {"sheetId": sheet_id, "rowIndex": row - 1, "columnIndex": column - 1},
            "rows": [{"values": [{"userEnteredValue": {kind: value}}]}],
            "fields": "userEnteredValue",
        }
    }


def submission_time(raw: object, zone: str, locale: str) -> str:
    """Prefer the native Sheets serial date. Text dates use the workbook locale."""
    try:
        tz = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        tz = IST
    if type(raw) in (int, float):
        try:
            moment = datetime(1899, 12, 30) + timedelta(days=raw)
        except (OverflowError, ValueError):
            return ""
    elif isinstance(raw, str):
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            date = "%m/%d/%Y" if locale == "en_US" else "%d/%m/%Y"
            for suffix in (" %H:%M:%S", " %H:%M", " %I:%M:%S %p", " %I:%M %p"):
                try:
                    moment = datetime.strptime(raw.strip(), date + suffix)
                    break
                except ValueError:
                    continue
            else:
                return ""
    else:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.astimezone(IST).isoformat(timespec="seconds")


@dataclass(frozen=True)
class SheetLayout:
    """One-based columns. Older sheets use C for status and D/E for count and token."""

    status: int
    manual: int | None
    count: int
    token: int

    @classmethod
    def from_header(cls, header: list[str]) -> "SheetLayout":
        if not header:
            raise ValueError("Missing form header")
        cells = {i: (value or "").strip() for i, value in enumerate(header, 1)}
        names = {i: re.sub(r"[^a-z0-9]+", " ", value.lower()).strip() for i, value in cells.items()}
        status = next((i for i, name in names.items() if name == "status"), 3)
        manual = next((i for i, name in names.items() if name in MANUAL_HEADERS), None)
        if status < 3 or manual in (1, 2, status):
            raise ValueError("Overlapping form columns")

        last_form_column = max(status, manual or 0)
        count = next(
            (i for i, value in cells.items() if i > last_form_column and value.isdigit()),
            4,
        )
        if count in (status, manual):
            count = last_form_column + 1
        token = next(
            (
                i
                for i, value in cells.items()
                if i > count and value and not value.isdigit() and names[i] not in FORM_HEADERS
            ),
            max(count, last_form_column) + 1,
        )
        return cls(status, manual, count, token)


class SubmissionSheet:
    def __init__(self, sheet_url: str, credentials_path: str | None = None):
        self.sheet_url = sheet_url
        self.queue_entries: dict[int, QueueEntry] = {}
        self._sources: dict[int, Confession] = {}
        self._queue: QueueTab
        self._history_book = None
        self._history_id = None
        with _sheet_operation("authenticate"):
            if credentials_path:
                self.client = gspread.service_account(filename=credentials_path)
            else:
                encoded = os.environ["GOOGLE_SHEETS_CREDENTIALS_FILE"]
                self.client = gspread.service_account_from_dict(
                    json.loads(base64.b64decode(encoded))
                )

    @cached_property
    def _book(self) -> gspread.Spreadsheet:
        return self.client.open_by_url(self.sheet_url)

    @cached_property
    def _form(self) -> gspread.Worksheet:
        return self._book.get_worksheet(0)

    def _header(self) -> tuple[list[str], SheetLayout]:
        header = self._form.row_values(1)
        return header, SheetLayout.from_header(header)

    def pending_submissions(self) -> list[Confession]:
        """Freeze the legacy pending boundary once, then scan across processed gaps."""
        with _sheet_operation("read submissions"):
            rows = self._form.get_all_values()
            if len(rows) < 2:
                return []
            layout = SheetLayout.from_header(rows[0])
            first = max(
                (n + 1 for n, row in enumerate(rows[1:], 2) if _value(row, layout.status).strip()),
                default=2,
            )
            self._queue = QueueTab.load(self._book, self._form.id, first)
            for number, entry in self._queue.entries.items():
                if entry.state not in {"publishing", "uncertain"}:
                    continue
                row = rows[number - 1] if number <= len(rows) else []
                if _value(row, layout.status).strip() not in {"0", "1"}:
                    print(
                        f"Check Instagram and reconcile row {number} and the counter before retrying."
                    )
                    raise ValueError("Unresolved publication may have used the next post number")
            self.queue_entries = {}
            dates = self._form.col_values(1, value_render_option=ValueRenderOption.unformatted)
            manual, regular = [], []
            for number, row in enumerate(rows[1:], 2):
                if _value(row, layout.status).strip() or not _value(row, 2).strip():
                    continue
                priority = _value(row, layout.manual).strip() == "1"
                if not priority and number < self._queue.first_row:
                    continue
                old = self._queue.entries.get(number)
                if old and old.state in {"publishing", "uncertain", "published", "skipped"}:
                    continue
                stamp = _value(row, 1)
                raw = dates[number - 1] if number <= len(dates) else stamp
                submitted = submission_time(raw, self._book.timezone, self._book.locale)
                self.queue_entries[number] = (
                    replace(old, submitted_at=submitted) if old else QueueEntry(number, submitted)
                )
                post = Confession(stamp, number, _value(row, 2), force_post=priority)
                (manual if priority else regular).append(post)
            self._sources = {post.row_num: post for post in manual + regular}
            return manual + regular[::-1]

    def save_queue(self) -> None:
        """Persist evaluated metadata and the active boundary before public side effects."""
        with _sheet_operation("save the queue"):
            changed = [
                replace(entry)
                for row, entry in self.queue_entries.items()
                if entry != self._queue.entries.get(row)
            ]
            self._queue.save(changed)

    def _check_rows(self, numbers: list[int], layout: SheetLayout) -> None:
        ranges = self._form.batch_get([f"{n}:{n}" for n in numbers])
        for number, values in zip(numbers, ranges, strict=True):
            source = self._sources[number]
            row = values[0] if values else []
            if (
                _value(row, 1) != source.timestamp
                or _value(row, 2) != source.text
                or _value(row, layout.status).strip()
                or (_value(row, layout.manual).strip() == "1") != source.force_post
            ):
                raise ValueError("Submission changed during processing")

    def begin_attempt(self, post: Confession) -> None:
        with _sheet_operation("reserve a publication"):
            _, layout = self._header()
            self._check_rows([post.row_num], layout)
            entry = self.queue_entries[post.row_num]
            updated = replace(entry, state="publishing", attempts=entry.attempts + 1)
            self._queue.save([updated])
            self.queue_entries[post.row_num] = updated

    def record_failure(self, post: Confession, *, uncertain: bool, review: bool = False) -> None:
        with _sheet_operation("record a failed attempt"):
            entry = self.queue_entries[post.row_num]
            state = "uncertain" if uncertain else "review" if review else "retry"
            updated = replace(entry, state=state)
            self._queue.save([updated])
            self.queue_entries[post.row_num] = updated

    def get_count(self) -> int:
        with _sheet_operation("read the post count"):
            header, layout = self._header()
            count = int(_value(header, layout.count).strip() or "0")
            if layout.count > len(header) or count < 0:
                raise ValueError("Missing or negative post count")
            return count

    def record_post(self, confession: Confession) -> None:
        """Confirm the counter, form status, priority and queue entry together."""
        number = confession.row_num
        if number < 2 or confession.count is None or confession.count < 1:
            raise ValueError("Expected a submission row and a positive post number")
        with _sheet_operation("record a published post"):
            header, layout = self._header()
            self._check_rows([number], layout)
            if int(_value(header, layout.count).strip() or "0") + 1 != confession.count:
                raise ValueError("Counter changed during publication")
            updates = [
                _cell(self._form.id, 1, layout.count, confession.count),
                _cell(self._form.id, number, layout.status, 1),
            ]
            if confession.force_post and layout.manual is not None:
                updates.append(_cell(self._form.id, number, layout.manual, ""))
            done = replace(self.queue_entries[number], state="published", token="")
            self._queue.save([done], extra_requests=updates)
            self.queue_entries[number] = done

    def mark_skipped(self, row_numbers: list[int]) -> None:
        if not row_numbers:
            return
        if any(row < 2 for row in row_numbers):
            raise ValueError("Expected submission rows")
        with _sheet_operation("record skipped submissions"):
            _, layout = self._header()
            self._check_rows(row_numbers, layout)
            updates = [_cell(self._form.id, row, layout.status, 0) for row in row_numbers]
            skipped = [
                replace(self.queue_entries[row], state="skipped", token="") for row in row_numbers
            ]
            self._queue.save(skipped, extra_requests=updates)
            self.queue_entries.update((item.row_num, item) for item in skipped)

    def get_instagram_access_token(self) -> str:
        with _sheet_operation("read the Instagram token"):
            header, layout = self._header()
            return _value(header, layout.token)

    def set_instagram_access_token(self, token: str) -> None:
        with _sheet_operation("update the Instagram token"):
            _, layout = self._header()
            self._form.batch_update([_update(1, layout.token, token)])

    def load_feed_history(self) -> list[str] | None:
        """Defer tab creation until a confirmed post. Never adopt an unfamiliar row."""
        self._history_book = self._history_id = None
        with _sheet_operation("read feed history"):
            try:
                tab = self._book.worksheet(HISTORY_TAB)
            except gspread.WorksheetNotFound:
                self._history_book = self._book
                return []
            row = tab.row_values(1, value_render_option=ValueRenderOption.formula)
            if (
                not row
                or row[0] != HISTORY_MARKER
                or len(row) > HISTORY_SIZE + 1
                or any(value not in IITK_CONTENT_CATEGORIES for value in row[1:])
            ):
                print("Unrecognized feed history. Leaving the worksheet untouched.")
                return None
            self._history_book = self._book
            self._history_id = tab.id
            return row[1:]

    def save_feed_history(self, recent: list[str]) -> None:
        if not 1 <= len(recent) <= HISTORY_SIZE or any(
            topic not in IITK_CONTENT_CATEGORIES for topic in recent
        ):
            raise ValueError("Invalid feed history")
        if self._history_book is None:
            raise RuntimeError("No writable feed history")

        requests = []
        sheet_id = self._history_id
        if sheet_id is None:
            sheet_id = secrets.randbelow(2**31 - 1) + 1
            properties = {
                "sheetId": sheet_id,
                "title": HISTORY_TAB,
                "gridProperties": {"rowCount": 1, "columnCount": HISTORY_SIZE + 1},
            }
            requests.append({"addSheet": {"properties": properties}})

        cells = [{"userEnteredValue": {"stringValue": key}} for key in [HISTORY_MARKER, *recent]]
        update = {
            "start": {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": 0},
            "rows": [{"values": cells}],
            "fields": "userEnteredValue",
        }
        requests.append({"updateCells": update})
        with _sheet_operation("save feed history"):
            self._history_book.batch_update({"requests": requests})
        self._history_id = sheet_id
