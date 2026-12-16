"""
collector/normalizer.py
=======================

Converts parsed device data into flat, typed rows ready for:
    * the database          (one InterfaceSnapshot row per interface per run)
    * Google Sheets         (one sheet row, columns in admin-defined order)
    * the portal table      (same row, filtered/ordered by ColumnConfig)

It also computes the **Status Flag** from admin-editable thresholds.

Column keys
-----------
Every column has a stable string key:

    Meta columns   : "timestamp", "device", "hostname", "region", "bundle",
                     "interface", "description", "status_flag", "raw_error_match"
    Counter columns: "<group>.<field>", e.g. "input-error-list.input-errors"

The group prefix is required because some names repeat across groups
(`input-fifo-errors` exists in both input-error-list and
ethernet-mac-statistics). These keys are what the Admin Panel stores when
choosing visible columns, order, and labels.

Status flag levels (most severe wins)
-------------------------------------
    ERROR - collection for this interface failed (no counters)
    DOWN  - admin-status up but oper-status down
    ALERT - a counter reached its alert threshold
    WARN  - a counter reached its warn threshold
    OK    - nothing exceeded
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from collector.juniper_client import CollectedInterface, DeviceCollection
from collector.parser import FIELD_GROUPS

# ---------------------------------------------------------------------------
# Column catalogue
# ---------------------------------------------------------------------------
META_COLUMNS: List[Tuple[str, str]] = [
    ("timestamp", "Timestamp"),
    ("device", "Device"),
    ("hostname", "Hostname"),
    ("region", "Region"),
    ("bundle", "Bundle (AE)"),
    ("interface", "Interface"),
    ("description", "Description"),
]
TRAILING_COLUMNS: List[Tuple[str, str]] = [
    ("status_flag", "Status Flag"),
    ("raw_error_match", "Raw Error Match Output"),
]

STATUS_ORDER = ["OK", "WARN", "ALERT", "DOWN", "ERROR"]   # low -> high severity


def counter_key(group: str, field: str) -> str:
    """Build the stable column key for a counter."""
    return f"{group}.{field}"


def all_columns() -> List[Dict[str, str]]:
    """
    Full, default-ordered column catalogue.

    Use case:
        Seeds the Admin Panel's ColumnConfig table on first run and acts as
        the fallback order if the admin has not customised anything.

    Returns a list of {"key", "label", "group"} dicts. Counter labels default
    to the Junos field name; admins can rename them.
    """
    cols = [{"key": k, "label": l, "group": "meta"} for k, l in META_COLUMNS]
    for group, fields in FIELD_GROUPS.items():
        for f in fields:
            cols.append({"key": counter_key(group, f), "label": f, "group": group})
    cols += [{"key": k, "label": l, "group": "meta"} for k, l in TRAILING_COLUMNS]
    return cols


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------
@dataclass
class ThresholdRule:
    """
    One status rule for one counter column.

    `warn` / `alert` are inclusive lower bounds (value >= alert -> ALERT).
    None disables that level. Values are compared against the raw counter
    (cumulative since last clear) - see suggestions about deltas.
    """

    key: str
    warn: Optional[float] = None
    alert: Optional[float] = None
    enabled: bool = True


# Sensible defaults for an ISP core/BNG. Seeded into the DB once; afterwards
# the Admin Panel is the source of truth.
DEFAULT_THRESHOLDS: List[ThresholdRule] = [
    ThresholdRule("input-error-list.input-errors", warn=1, alert=1000),
    ThresholdRule("input-error-list.framing-errors", warn=1, alert=100),
    ThresholdRule("input-error-list.input-runts", warn=1, alert=100),
    ThresholdRule("input-error-list.input-discards", warn=1000, alert=100000),
    ThresholdRule("input-error-list.input-l3-incompletes", warn=1000, alert=100000),
    ThresholdRule("output-error-list.output-errors", warn=1, alert=1000),
    ThresholdRule("output-error-list.carrier-transitions", warn=5, alert=50),
    ThresholdRule("output-error-list.output-drops", warn=100000, alert=10000000),
    ThresholdRule("output-error-list.mtu-errors", warn=1, alert=1000),
    ThresholdRule("output-error-list.hs-link-crc-errors", warn=1, alert=100),
    ThresholdRule("ethernet-mac-statistics.input-crc-errors", warn=1, alert=100),
    ThresholdRule("ethernet-mac-statistics.output-crc-errors", warn=1, alert=100),
    # Uncorrectable FEC = real packet loss -> alert on first occurrence.
    ThresholdRule("ethernet-fec-statistics.fec_nccw_count", warn=None, alert=1),
    ThresholdRule("ethernet-fec-statistics.fec_ccw_error_rate", warn=1, alert=100),
]


def _max_status(a: str, b: str) -> str:
    """Return the more severe of two status strings."""
    return a if STATUS_ORDER.index(a) >= STATUS_ORDER.index(b) else b


def evaluate_status(
    row: Mapping[str, Any],
    rules: Iterable[ThresholdRule],
) -> Tuple[str, List[str]]:
    """
    Compute the status flag for one normalized row.

    Returns:
        (status, reasons) where reasons are short strings such as
        "ALERT ethernet-fec-statistics.fec_nccw_count=4 >= 1", shown as a
        tooltip in the portal and written to the sheet for context.
    """
    if row.get("_collection_error"):
        return "ERROR", [str(row["_collection_error"])]

    status, reasons = "OK", []

    if (row.get("_admin_status") == "up") and (row.get("_oper_status") == "down"):
        status, reasons = "DOWN", ["admin up / oper down"]

    for rule in rules:
        if not rule.enabled:
            continue
        value = row.get(rule.key)
        if value is None:           # counter not supported on this port
            continue
        if rule.alert is not None and value >= rule.alert:
            status = _max_status(status, "ALERT")
            reasons.append(f"ALERT {rule.key}={value} >= {rule.alert:g}")
        elif rule.warn is not None and value >= rule.warn:
            status = _max_status(status, "WARN")
            reasons.append(f"WARN {rule.key}={value} >= {rule.warn:g}")

    return status, reasons


# ---------------------------------------------------------------------------
# Region detection
# ---------------------------------------------------------------------------
# Hostname convention: <vendor>-<site>-<nn>[_<model>], e.g. jnpr-klpr-01_MX960
_SITE_RE = re.compile(r"^[a-z]+-([a-z0-9]+)-\d+", re.IGNORECASE)


def detect_region(hostname: Optional[str], region_map: Optional[Mapping[str, str]] = None) -> str:
    """
    Derive the Region column from the hostname.

    1. Extract the site code ("jnpr-klpr-01" -> "klpr").
    2. If the admin-maintained `region_map` has it (e.g. {"klpr": "Kathmandu"}),
       return the mapped name; otherwise return the site code upper-cased.
    3. Unknown format -> "UNKNOWN".
    """
    m = _SITE_RE.match(hostname or "")
    if not m:
        return "UNKNOWN"
    site = m.group(1).lower()
    if region_map and site in region_map:
        return region_map[site]
    return site.upper()


# ---------------------------------------------------------------------------
# Row building
# ---------------------------------------------------------------------------
def normalize_interface(
    item: CollectedInterface,
    *,
    device: str,
    hostname: Optional[str],
    region: str,
    timestamp: datetime,
    rules: Iterable[ThresholdRule],
) -> Dict[str, Any]:
    """
    Flatten one CollectedInterface into a dict keyed by column key.

    Keys starting with "_" are internal (used for status evaluation and DB
    columns like admin/oper status) and are not shown as portal columns.
    """
    row: Dict[str, Any] = {
        "timestamp": timestamp.isoformat(timespec="seconds"),
        "device": device,
        "hostname": hostname or device,
        "region": region,
        "bundle": item.bundle or "",
        "interface": item.name,
        "description": item.description or (item.errors.description if item.errors else "") or "",
        "_admin_status": item.admin_status,
        "_oper_status": item.oper_status,
        "_collection_error": item.error,
    }

    # Counter columns: always present as keys (None when unavailable) so
    # every row has the same shape for the DB and the sheet.
    for group, fields in FIELD_GROUPS.items():
        values = item.errors.groups.get(group, {}) if item.errors else {}
        for f in fields:
            row[counter_key(group, f)] = values.get(f)

    status, reasons = evaluate_status(row, rules)
    row["status_flag"] = status
    row["_status_reasons"] = reasons
    row["raw_error_match"] = item.errors.raw_error_match if item.errors else (item.error or "")
    return row


def normalize_collection(
    collection: DeviceCollection,
    rules: Optional[Iterable[ThresholdRule]] = None,
    region_map: Optional[Mapping[str, str]] = None,
    timestamp: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """
    Normalize every interface of one device run.

    All rows of the same run share one timestamp (UTC) so they can be
    grouped as a single snapshot in the DB and the sheet.
    """
    rules = list(rules if rules is not None else DEFAULT_THRESHOLDS)
    ts = timestamp or datetime.now(timezone.utc)
    hostname = collection.hostname or collection.device
    region = detect_region(hostname, region_map)

    return [
        normalize_interface(
            item,
            device=collection.device,
            hostname=hostname,
            region=region,
            timestamp=ts,
            rules=rules,
        )
        for item in collection.interfaces
    ]


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> Any:
    """
    Neutralise spreadsheet formula injection (CSV / Google Sheets).

    Interface descriptions come from the device and are free text an operator
    can set to e.g. '=IMPORTXML(...)'. Prefixing with an apostrophe makes
    Sheets/Excel treat the cell as literal text. Numbers are left untouched.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def project_row(row: Mapping[str, Any], column_keys: Iterable[str]) -> List[Any]:
    """
    Return the row's values in the requested column order.

    Use case:
        Google Sheets append and CSV export call this with the admin's
        visible-column order. None becomes "" so sheets show blank, not "None".
        String cells are passed through safe_cell() to block formula injection.
    """
    return ["" if row.get(k) is None else safe_cell(row.get(k)) for k in column_keys]
