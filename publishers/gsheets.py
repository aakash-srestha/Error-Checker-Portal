"""
publishers/gsheets.py
=====================

Publishes normalized interface rows to Google Sheets using one of two transports:
1. "gspread" - Official Google Sheets API via a Service Account JSON key file.
2. "webhook" - HTTPS POST to the deployed Google Apps Script Web App bridge
               (matches the contract in `google_apps_script_bridge.gs`).

Use case
--------
Called at the end of a collection run by `collector/service.py`. It reads the
admin-configured `SheetTarget` (spreadsheet ID, tab name, transport, and column
projection) so admins can change the target sheet or columns live from the
Admin Panel without restarting Flask.

Resilience rule
---------------
Google Sheets is a secondary sink; the local database is the system of record.
Any network, quota, or permission error is caught and raised as `PublishError`
so the collection service can mark `CollectionRun.sheet_status` while preserving
all collected rows in SQLAlchemy.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple
from urllib import error as urlerror
from urllib import request as urlrequest

from collector.normalizer import project_row

log = logging.getLogger(__name__)

# Matches either a bare spreadsheet ID or a full docs.google.com URL so admins
# can paste whichever they have into the Admin Panel.
_SHEET_URL_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9-_]+)")


class PublishError(Exception):
    """Raised when appending rows to Google Sheets fails."""


def clean_spreadsheet_id(raw: str) -> str:
    """
    Accept either a raw Spreadsheet ID or a full Google Sheets URL and return
    just the ID string.

    Example:
        "https://docs.google.com/spreadsheets/d/1AbCdEf.../edit#gid=0"
        -> "1AbCdEf..."
    """
    text = (raw or "").strip()
    match = _SHEET_URL_RE.search(text)
    return match.group(1) if match else text


def build_sheet_payload(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[Tuple[str, str]],
) -> Tuple[List[str], List[List[Any]]]:
    """
    Project normalized row dicts into (headers, matrix) using an ordered sequence
    of `(column_key, column_label)` pairs from `ColumnConfig`.

    Use case:
        Ensures the header row and data cells stay strictly aligned even after
        an admin reorders, renames, or hides columns in the Admin Panel.
    """
    keys = [key for key, _label in columns]
    headers = [label for _key, label in columns]
    matrix = [project_row(row, keys) for row in rows]
    return headers, matrix


def _publish_via_gspread(
    *,
    credentials_file: str,
    credentials_json: str = "",
    spreadsheet_id: str,
    worksheet_name: str,
    headers: List[str],
    matrix: List[List[Any]],
) -> str:
    """
    Append `matrix` to `spreadsheet_id` / `worksheet_name` using `gspread` and
    either an inline Service Account JSON env var (`credentials_json`, ideal
    for Render) or a Service Account JSON file on disk (`credentials_file`).

    Automatically creates the worksheet tab and writes `headers` on row 1 if
    the tab does not exist or is completely empty.
    """
    cred_dict: Dict[str, Any] | None = None
    if credentials_json and credentials_json.strip():
        try:
            cred_dict = json.loads(credentials_json)
        except json.JSONDecodeError as exc:
            raise PublishError("GSHEET_CREDENTIALS_JSON is not valid JSON") from exc

    cred_path = Path(credentials_file)
    if cred_dict is None and not cred_path.is_file():
        raise PublishError(
            f"Service account file not found ({cred_path}) and GSHEET_CREDENTIALS_JSON is unset"
        )

    sheet_id = clean_spreadsheet_id(spreadsheet_id)
    if not sheet_id:
        raise PublishError("Spreadsheet ID is empty; configure it in the Admin Panel")

    try:
        import gspread
    except ImportError as exc:
        raise PublishError("gspread is not installed (run pip install -r requirements.txt)") from exc

    try:
        if cred_dict is not None:
            client = gspread.service_account_from_dict(cred_dict)
        else:
            client = gspread.service_account(filename=str(cred_path))
        spreadsheet = client.open_by_key(sheet_id)
        try:
            worksheet = spreadsheet.worksheet(worksheet_name)
        except gspread.WorksheetNotFound:
            worksheet = spreadsheet.add_worksheet(
                title=worksheet_name,
                rows=max(len(matrix) + 100, 1000),
                cols=max(len(headers), 20),
            )

        existing = worksheet.row_values(1)
        if not existing:
            worksheet.append_row(headers, value_input_option="USER_ENTERED")
            _format_gspread_header(worksheet, len(headers))
        elif existing != headers:
            # Update row 1 when admin changes column labels/order so new appends
            # remain clear. Historical rows keep their written values.
            worksheet.update("A1", [headers], value_input_option="USER_ENTERED")
            _format_gspread_header(worksheet, len(headers))

        if matrix:
            # RAW: values are stored literally, never evaluated as formulas.
            worksheet.append_rows(matrix, value_input_option="RAW")
    except Exception as exc:  # noqa: BLE001 - wrap all gspread/google-auth errors
        raise PublishError(f"gspread error: {exc}") from exc

    return f"OK: appended {len(matrix)} row(s) via gspread to '{worksheet_name}'"


def _format_gspread_header(worksheet: Any, num_cols: int) -> None:
    """
    Apply dark header styling and freeze row 1 (+ first 6 identifier columns)
    when publishing directly via gspread. Best-effort: never fails the append.
    """
    try:
        worksheet.freeze(rows=1, cols=6 if num_cols >= 6 else 0)
        worksheet.format(
            "1:1",
            {
                "backgroundColor": {"red": 0.067, "green": 0.094, "blue": 0.153},
                "textFormat": {
                    "bold": True,
                    "fontSize": 10,
                    "foregroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0},
                },
                "horizontalAlignment": "CENTER",
                "verticalAlignment": "MIDDLE",
                "wrapStrategy": "WRAP",
            },
        )
    except Exception:  # noqa: BLE001 - formatting must not abort data writes
        pass


def _publish_via_webhook(
    *,
    webhook_url: str,
    worksheet_name: str,
    headers: List[str],
    matrix: List[List[Any]],
    webhook_token: str = "",
    timeout: int = 20,
) -> str:
    """
    Append `matrix` by POSTing JSON to `google_apps_script_bridge.gs`.

    Uses stdlib `urllib.request` so offline tests and basic runs work without
    requiring third-party HTTP libraries; follows Apps Script 302 redirects
    on response automatically when reading GET redirects, or handles standard
    JSON responses.
    """
    if not webhook_url:
        raise PublishError("GOOGLE_APPS_SCRIPT_WEBHOOK_URL is not configured")

    payload_dict: Dict[str, Any] = {
        "worksheet_name": worksheet_name,
        "headers": headers,
        "rows": matrix,
    }
    if webhook_token:
        payload_dict["token"] = webhook_token
    body = json.dumps(payload_dict).encode("utf-8")

    req = urlrequest.Request(
        webhook_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urlerror.HTTPError as exc:
        if exc.code == 401:
            raise PublishError(
                "Webhook HTTP 401 Unauthorized: In Google Apps Script -> Deploy -> "
                "Manage deployments -> Edit, ensure 'Execute as: Me' and "
                "'Who has access: Anyone' (using the /exec URL, not /dev)."
            ) from exc
        raise PublishError(f"Webhook request failed: HTTP Error {exc.code}: {exc.reason}") from exc
    except (urlerror.URLError, OSError) as exc:
        raise PublishError(f"Webhook request failed: {exc}") from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = {"status": "ok"}

    if parsed.get("status") != "ok":
        raise PublishError(f"Webhook error: {parsed.get('message', raw[:200])}")

    count = parsed.get("appended_rows", len(matrix))
    return f"OK: appended {count} row(s) via webhook to '{worksheet_name}'"


def publish_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    columns: Sequence[Tuple[str, str]],
    publisher: str,
    spreadsheet_id: str,
    worksheet_name: str,
    credentials_file: str = "",
    credentials_json: str = "",
    webhook_url: str = "",
    webhook_token: str = "",
) -> str:
    """
    Unified entry point called by the collection service.

    Args:
        rows:             Normalized row dicts from `normalize_collection()`.
        columns:          Ordered `(key, label)` pairs to write.
        publisher:        "gspread" or "webhook".
        spreadsheet_id:   Target Google Sheet ID or URL.
        worksheet_name:   Target tab name inside the spreadsheet.
        credentials_file: Path to `service_account.json` (for gspread).
        webhook_url:      Apps Script Web App URL (for webhook).

    Returns:
        Human-readable status message stored on `CollectionRun.sheet_status`
        and `SheetTarget.last_status`.
    """
    if not rows:
        return "SKIPPED: 0 rows collected"

    headers, matrix = build_sheet_payload(rows, columns)
    mode = (publisher or "gspread").strip().lower()

    log.info("publishing %d row(s) to tab=%r via %s", len(matrix), worksheet_name, mode)
    if mode == "webhook":
        return _publish_via_webhook(
            webhook_url=webhook_url,
            worksheet_name=worksheet_name,
            headers=headers,
            matrix=matrix,
            webhook_token=webhook_token,
        )
    if mode == "gspread":
        return _publish_via_gspread(
            credentials_file=credentials_file,
            credentials_json=credentials_json,
            spreadsheet_id=spreadsheet_id,
            worksheet_name=worksheet_name,
            headers=headers,
            matrix=matrix,
        )
    raise PublishError(f"Unknown sheet publisher mode: {mode!r}")
