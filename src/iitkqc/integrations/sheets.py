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
from iitkqc.editorial.duplicates import content_key
from iitkqc.editorial.topics import IITK_CONTENT_CATEGORIES
from iitkqc.integrations.queue_tab import QueueEntry, QueueTab
from iitkqc.models import Confession

HISTORY_TAB = "QC feed history"
HISTORY_MARKER = "qc-feed-v1"
MANUAL_HEADERS = {"post", "manual post", "force post", "priority post", "bypass ai"}
CONFESSION_HEADERS = {"your confession", "confession", "confession text"}
FORM_HEADERS = {
    "timestamp",
    *CONFESSION_HEADERS,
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


def _header_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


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
            for suffix in (" %H:%M:%S", " %H:%M", " %I:%M:%S %p", " %I:%M %p", ""):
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
        names = {i: _header_name(value) for i, value in cells.items()}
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
        self.published_content: dict[str, int] = {}
        self.published_texts: list[tuple[int, str]] = []
        self.unverified_content: dict[str, int] = {}
        self.unverified_texts: list[tuple[int, str]] = []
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

    def _remember_history(self, text: str, status: str = "", source_row: int = 0) -> None:
        key = content_key(text)
        if not key or status.strip() == "0":
            return
        if status.strip() == "1":
            self.published_content.setdefault(key, source_row)
            self.published_texts.append((source_row, text))
        else:
            self.unverified_content.setdefault(key, source_row)
            self.unverified_texts.append((source_row, text))

    def _read_other_sources(self) -> None:
        """Discover source tabs, then read only their duplicate-check columns once."""
        seen = {self._form.id}
        for source in self._book.worksheets():
            if source.id in seen or source.title.strip().casefold().startswith("qc "):
                continue
            seen.add(source.id)
            header = source.row_values(1)
            names = [_header_name(value) for value in header]
            text_columns = [i for i, name in enumerate(names, 1) if name in CONFESSION_HEADERS]
            if "timestamp" in names and text_columns:
                if names.count("timestamp") != 1 or len(text_columns) != 1:
                    raise ValueError("Ambiguous submission history columns")
                if names.count("status") > 1:
                    raise ValueError("Ambiguous submission history status")
                if source.row_count < 2:
                    continue
                text_column = rowcol_to_a1(1, text_columns[0])[:-1]
                ranges = [f"{text_column}2:{text_column}"]
                if "status" in names:
                    status_column = rowcol_to_a1(1, names.index("status") + 1)[:-1]
                    ranges.append(f"{status_column}2:{status_column}")
                columns = source.batch_get(ranges)
                if len(columns) != len(ranges):
                    raise ValueError("Incomplete submission history")
                statuses = columns[1] if len(columns) == 2 else []
                for index, row in enumerate(columns[0]):
                    status = _value(statuses[index], 1) if index < len(statuses) else ""
                    self._remember_history(_value(row, 1), status)
                continue

            # A legacy source has no header or status. Require several consistent
            # date/text rows before treating any of its text as unverified history.
            def legacy_row(row: list[str]) -> bool:
                return (
                    len(row) == 2
                    and bool(_value(row, 2).strip())
                    and bool(submission_time(row[0], self._book.timezone, self._book.locale))
                )

            if not legacy_row(header):
                continue
            last_sample = min(5, source.row_count)
            sample = [header]
            if last_sample >= 2:
                sample.extend(source.get(f"A2:B{last_sample}"))
            if len(sample) < 2 or not all(legacy_row(row) for row in sample):
                continue
            for row in sample:
                self._remember_history(row[1])
            if source.row_count > last_sample:
                [texts] = source.batch_get([f"B{last_sample + 1}:B"])
                for row in texts:
                    self._remember_history(_value(row, 1))

    def pending_submissions(self) -> list[Confession]:
        """Freeze the legacy pending boundary once, then scan across processed gaps."""
        with _sheet_operation("read submissions"):
            self.published_content = {}
            self.published_texts = []
            self.unverified_content = {}
            self.unverified_texts = []
            rows = self._form.get_all_values()
            layout = SheetLayout.from_header(rows[0]) if rows else None
            status_column = layout.status if layout else None
            first = max(
                (n + 1 for n, row in enumerate(rows[1:], 2) if _value(row, status_column).strip()),
                default=2,
            )
            self._queue = QueueTab.load(self._book, self._form.id, first)
            self.queue_entries = {}
            self._sources = {}
            for number, entry in sorted(self._queue.entries.items()):
                source = rows[number - 1] if number <= len(rows) else []
                reconciled = entry.state in {"publishing", "uncertain"} and (
                    _value(source, status_column).strip() == "1"
                )
                if (entry.state == "published" or reconciled) and entry.content_key:
                    self.published_content.setdefault(entry.content_key, number)
            for number, row in enumerate(rows[1:], 2):
                text = _value(row, 2)
                entry = self._queue.entries.get(number)
                published = _value(row, status_column).strip() == "1"
                if not text.strip() or not (published or entry and entry.state == "published"):
                    continue
                key = content_key(text)
                if not key or not published and entry.content_key != key:
                    continue
                self.published_content[key] = min(number, self.published_content.get(key, number))
                # Bounded by actual published source rows; never stored in the queue or logged.
                self.published_texts.append((number, text))
            for number, entry in self._queue.entries.items():
                if entry.state not in {"publishing", "uncertain"}:
                    continue
                row = rows[number - 1] if number <= len(rows) else []
                if _value(row, status_column).strip() not in {"0", "1"}:
                    print(
                        f"Check Instagram and reconcile row {number} and the counter before retrying."
                    )
                    raise ValueError("Unresolved publication may have used the next post number")
            if len(rows) < 2:
                return []
            dates = None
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
                if dates is None:
                    dates = self._form.col_values(
                        1, value_render_option=ValueRenderOption.unformatted
                    )
                stamp = _value(row, 1)
                raw = dates[number - 1] if number <= len(dates) else stamp
                submitted = submission_time(raw, self._book.timezone, self._book.locale)
                self.queue_entries[number] = (
                    replace(old, submitted_at=submitted) if old else QueueEntry(number, submitted)
                )
                post = Confession(stamp, number, _value(row, 2), force_post=priority)
                (manual if priority else regular).append(post)
            self._sources = {post.row_num: post for post in manual + regular}
            for number, row in enumerate(rows[1:], 2):
                status = _value(row, status_column).strip()
                entry = self._queue.entries.get(number)
                if (
                    number not in self._sources
                    and status not in {"0", "1"}
                    and not (entry and entry.state in {"published", "skipped"})
                ):
                    self._remember_history(_value(row, 2), status, number)
            if manual or regular:
                self._read_other_sources()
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

    def record_post(self, confession: Confession, *, media_id: str = "") -> None:
        """Confirm the receipt, counter, form status and priority in one atomic batch."""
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
            source = self._sources[number].text
            done = replace(
                self.queue_entries[number],
                state="published",
                token="",
                decision="published",
                media_id=media_id,
                published_at=datetime.now(IST).isoformat(timespec="seconds"),
                content_key=content_key(source),
            )
            self._queue.save([done], extra_requests=updates)
            self.queue_entries[number] = done
            if done.content_key:
                self.published_content[done.content_key] = min(
                    number, self.published_content.get(done.content_key, number)
                )
                self.published_texts.append((number, source))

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
