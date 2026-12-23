"""Stage preselected reserve submissions through the active form."""

from gspread import Spreadsheet, Worksheet, WorksheetNotFound
from gspread.utils import ValueRenderOption

from iitkqc.editorial.duplicates import content_key

RESERVE_TAB = "QC Reserve"
RESERVE_HEADERS = ("Timestamp", "Confession", "State")


def stage_reserve(
    book: Spreadsheet, form: Worksheet, blocked: set[str], *, keep_one: bool = False
) -> bool:
    """Move the first eligible reserve row forward while holding the form lock."""
    try:
        reserve = book.worksheet(RESERVE_TAB)
    except WorksheetNotFound:
        return False

    if reserve.id == form.id:
        return False
    rows = reserve.get_all_values(value_render_option=ValueRenderOption.formula)
    if not rows or tuple(rows[0]) != RESERVE_HEADERS:
        return False

    next_row = None
    for index, row in enumerate(rows[1:], 1):
        if len(row) != len(RESERVE_HEADERS):
            continue
        timestamp, confession, state = row
        if (
            state != "ready"
            or type(timestamp) not in (str, int, float)
            or not str(timestamp).strip()
            or not isinstance(confession, str)
            or len(confession.strip()) < 60
        ):
            continue
        key = content_key(confession)
        if not key or key in blocked:
            continue

        if next_row is None:
            next_row = index, timestamp, confession, key
        elif next_row[3] == key:
            continue
        if not keep_one or next_row[0] != index:
            break
    else:
        return False

    index, timestamp, confession, _ = next_row
    kind = "stringValue" if isinstance(timestamp, str) else "numberValue"
    append = {
        "sheetId": form.id,
        "rows": [
            {
                "values": [
                    {"userEnteredValue": {kind: timestamp}},
                    {"userEnteredValue": {"stringValue": confession}},
                ]
            }
        ],
        "fields": "userEnteredValue",
    }
    mark = {
        "start": {"sheetId": reserve.id, "rowIndex": index, "columnIndex": 2},
        "rows": [{"values": [{"userEnteredValue": {"stringValue": "queued"}}]}],
        "fields": "userEnteredValue",
    }
    book.batch_update({"requests": [{"appendCells": append}, {"updateCells": mark}]})
    return True
