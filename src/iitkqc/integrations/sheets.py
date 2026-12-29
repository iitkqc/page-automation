import base64
import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import cached_property
from hashlib import sha256
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import gspread
from gspread.utils import ValueRenderOption, rowcol_to_a1

from iitkqc.editorial.diversity import HISTORY_SIZE, IST
from iitkqc.editorial.duplicates import content_key
from iitkqc.editorial.topics import IITK_CONTENT_CATEGORIES
from iitkqc.integrations.queue_tab import QueueEntry, QueueTab
from iitkqc.integrations.reserve import RESERVE_HEADERS, RESERVE_TAB, stage_reserve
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

    def _queued_reserves(self) -> set[tuple[str, str]]:
        """Match a staged copy by the original instant and exact submission text."""
        try:
            tab = self._book.worksheet(RESERVE_TAB)
        except gspread.WorksheetNotFound:
            return set()
        rows = tab.get_all_values(value_render_option=ValueRenderOption.formula)
        if tab.id == self._form.id or not rows or tuple(rows[0]) != RESERVE_HEADERS:
            return set()
        queued = set()
        for row in rows[1:]:
            if len(row) != 3 or row[2] != "queued" or not isinstance(row[1], str):
                continue
            stamp = submission_time(row[0], self._book.timezone, self._book.locale)
            if stamp:
                queued.add((stamp, row[1]))
        return queued

    def pending_submissions(self, *, nightly: bool = False) -> list[Confession]:
        """Match decisions to submissions before using current row numbers for writes."""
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
            self._queue_repairs: dict[str | int, QueueEntry] = {}
            self._migrated_keys: dict[str, int] = {}
            dates = (
                self._form.col_values(1, value_render_option=ValueRenderOption.unformatted)
                if any(_value(row, 2).strip() for row in rows[1:])
                else []
            )
            submitted = {}
            source_keys = {}
            content_keys = {}
            for number, row in enumerate(rows[1:], 2):
                text = _value(row, 2)
                if not text.strip():
                    continue
                stamp = _value(row, 1)
                raw = dates[number - 1] if number <= len(dates) else stamp
                date = submission_time(raw, self._book.timezone, self._book.locale)
                submitted[number] = date
                source_keys[number] = sha256(
                    json.dumps([stamp, text], ensure_ascii=False).encode()
                ).hexdigest()
                content_keys[number] = content_key(text)

            matched = self._match_queue(rows, status_column, submitted, source_keys, content_keys)
            cutoff = min(
                (
                    datetime.fromisoformat(entry.evaluated_at)
                    for entry in self._queue.entries.values()
                    if entry.evaluated_at
                ),
                default=None,
            )
            queued = self._queued_reserves() if nightly and source_keys else set()
            manual, regular = [], []
            seen_sources = set()
            for number, key in source_keys.items():
                row = rows[number - 1]
                text = _value(row, 2)
                status = _value(row, status_column).strip()
                priority = _value(row, layout.manual).strip() == "1"
                entry = matched.get(number)
                repeated_source = key in seen_sources
                seen_sources.add(key)
                if status == "1" or entry and entry.state == "published":
                    self._remember_history(text, "1", number)
                    continue
                if status or repeated_source:
                    if status not in {"", "0"}:
                        self._remember_history(text, status, number)
                    continue
                date = submitted[number]
                from_reserve = (date, text) in queued and not priority
                if entry and entry.state == "skipped":
                    if not (
                        from_reserve
                        and entry.decision == "low_score"
                        and entry.content_key == content_keys[number]
                        and not entry.attempts
                    ):
                        continue
                    entry = QueueEntry(number, date, source_key=key)
                if entry is None:
                    # Existing v1 evaluations bound the one-time recovery. A newer form
                    # response remains new even if archiving moved it above the old floor.
                    migrated_history = (
                        self._queue.needs_identity_migration
                        and number < self._queue.first_row
                        and not (cutoff and date and datetime.fromisoformat(date) > cutoff)
                    )
                    entry = QueueEntry(number, date, source_key=key)
                    if migrated_history and not priority:
                        entry.state = "historical"
                        self._queue_repairs[key] = entry
                if entry.state == "historical":
                    if not priority:
                        self._remember_history(text, "", number)
                        continue
                    entry = replace(entry, state="pending")
                self.queue_entries[number] = entry
                post = Confession(
                    _value(row, 1), number, text, force_post=priority, from_reserve=from_reserve
                )
                (manual if priority else regular).append(post)
            self._sources = {post.row_num: post for post in manual + regular}
            if self._sources:
                self._read_other_sources()
            return manual + regular[::-1]

    def _match_queue(
        self,
        rows: list[list[str]],
        status_column: int | None,
        submitted: dict[int, str],
        source_keys: dict[int, str],
        content_keys: dict[int, str],
    ) -> dict[int, QueueEntry]:
        by_source = {}
        by_content = {}
        for number, key in source_keys.items():
            by_source.setdefault(key, []).append(number)
            by_content.setdefault((submitted[number], content_keys[number]), []).append(number)

        matched = {}
        for key, entry in sorted(
            self._queue.entries.items(), key=lambda item: not item[1].source_key
        ):
            number = entry.row_num
            if entry.source_key:
                candidates = by_source.get(entry.source_key, [])
            elif entry.content_key:
                candidates = by_content.get((entry.submitted_at, entry.content_key), [])
            elif (
                number in submitted
                and submitted[number] == entry.submitted_at
                and entry.state not in {"skipped", "published"}
                and (entry.submitted_at or entry.state not in {"publishing", "uncertain"})
            ):
                candidates = [number]
            else:
                candidates = []
            source = candidates[0] if candidates else None
            if entry.state in {"publishing", "uncertain"}:
                status = (
                    _value(rows[source - 1], status_column).strip() if len(candidates) == 1 else ""
                )
                if status not in {"0", "1"}:
                    print(
                        f"Check Instagram and reconcile the reserved submission "
                        f"last recorded at row {number} before retrying."
                    )
                    raise ValueError("Unresolved publication may have used the next post number")
                entry = replace(entry, state="published" if status == "1" else "skipped", token="")
                self._queue_repairs[key] = entry
            if entry.state == "published" and entry.content_key:
                history_row = source or number
                self.published_content.setdefault(entry.content_key, history_row)
            if source is None:
                continue
            if source in matched:
                # A prior v1 record may still exist for an unrelated reused row.
                if not entry.source_key:
                    continue
                raise ValueError("Two queue records refer to the same submission")
            source_key = source_keys[source]
            updated = replace(
                entry,
                row_num=source,
                submitted_at=submitted[source],
                source_key=source_key,
                duplicate_of=0 if source != number else entry.duplicate_of,
            )
            matched[source] = updated
            if not entry.source_key:
                self._migrated_keys[source_key] = number
                self._queue_repairs.pop(key, None)
                self._queue_repairs[source_key] = updated
            elif updated != self._queue.entries[key]:
                self._queue_repairs[source_key] = updated
        return matched

    def published_on(self, day: date) -> bool:
        """Use confession receipts even when the source row has moved to the archive."""
        return any(
            entry.state == "published"
            and entry.published_at
            and datetime.fromisoformat(entry.published_at).astimezone(IST).date() == day
            for entry in self._queue.entries.values()
        )

    @property
    def has_queue_repairs(self) -> bool:
        return bool(self._queue_repairs)

    def stage_reserve(self, *, keep_one: bool) -> bool:
        """Stage a reviewed reserve only after checking the current source and history."""
        with _sheet_operation("stage a reserve submission"):
            if not self._sources:
                self._read_other_sources()
            blocked = set(self.published_content) | set(self.unverified_content)
            # Also protect active pending, held and rejected submissions from re-entry.
            for value in self._form.col_values(2)[1:]:
                if key := content_key(value):
                    blocked.add(key)
            return stage_reserve(self._book, self._form, blocked, keep_one=keep_one)

    def save_queue(self) -> None:
        """Persist evaluated metadata and repaired identities before public side effects."""
        with _sheet_operation("save the queue"):
            changed = dict(self._queue_repairs)
            for entry in self.queue_entries.values():
                if entry != self._queue.entries.get(entry.storage_key):
                    changed[entry.storage_key] = entry
            self._queue.save(list(changed.values()), migrated_keys=self._migrated_keys)
            self._queue_repairs.clear()
            self._migrated_keys.clear()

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
