"""
collector/delta.py
==================

Computes counter deltas between two snapshots of the same Juniper device.

Why this module is critical for Juniper CRC auditing
----------------------------------------------------
Junos interface error counters (`input-crc-errors`, `framing-errors`,
`output-drops`, `fec_nccw_count`, etc.) are monotonically increasing totals
since boot or since an engineer last ran `clear interfaces statistics`.
A port showing `input-crc-errors = 450` might have taken a 2-second fiber
maintenance hit three months ago and been completely clean ever since — or it
might be taking 50 new CRCs every minute right now.

Comparing a target `CollectionRun` against an earlier baseline `CollectionRun`
for the same router separates **actively degrading links (`GROWING`)** from
**historical static counts (`STABLE`)**.

Edge cases handled
------------------
1. Counter reset (`current < previous`): happens when `clear interfaces
   statistics` ran or the FPC rebooted between the two runs. Flagged as
   `RESET` and the post-clear count (`current`) is treated as the new delta
   if non-zero.
2. Newly discovered interface (absent in baseline): flagged as `NEW`.
3. Unsupported counters (`None`): skipped cleanly without false positives.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from collector.normalizer import counter_key
from collector.parser import FIELD_GROUPS


def all_counter_keys() -> List[str]:
    """Return every canonical `<group>.<field>` counter key in schema order."""
    return [
        counter_key(group, field)
        for group, fields in FIELD_GROUPS.items()
        for field in fields
    ]


def _parse_iso_seconds(ts_a: Optional[str], ts_b: Optional[str]) -> Optional[float]:
    """
    Return `(ts_b - ts_a)` in seconds from ISO-8601 strings, or `None` if
    either timestamp cannot be parsed.
    """
    if not ts_a or not ts_b:
        return None
    try:
        dt_a = datetime.fromisoformat(ts_a)
        dt_b = datetime.fromisoformat(ts_b)
        return max(0.0, (dt_b - dt_a).total_seconds())
    except ValueError:
        return None


def compare_interface_rows(
    base_row: Optional[Mapping[str, Any]],
    target_row: Mapping[str, Any],
    keys: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """
    Compare one interface's normalized row against its earlier baseline row.

    Args:
        base_row:   Earlier row for the same interface, or `None` if the port
                    did not exist in the baseline run.
        target_row: Newer row being inspected.
        keys:       Optional subset of counter keys to compare; defaults to all
                    33 counters in `FIELD_GROUPS`.

    Returns:
        A summary dict containing:
          * `interface`, `bundle`, `description`, `status_flag`
          * `delta_state`: `"GROWING"` | `"STABLE"` | `"RESET"` | `"NEW"`
          * `elapsed_seconds`: float or None
          * `deltas`: `{counter_key: delta_number}` for every compared key
          * `growing_summary`: semicolon-joined string of positive increases,
            e.g. `"ethernet-mac-statistics.input-crc-errors=+14 (12 -> 26)"`
    """
    check_keys = list(keys) if keys is not None else all_counter_keys()

    if base_row is None:
        return {
            "interface": target_row.get("interface", ""),
            "bundle": target_row.get("bundle", ""),
            "description": target_row.get("description", ""),
            "status_flag": target_row.get("status_flag", "OK"),
            "delta_state": "NEW",
            "elapsed_seconds": None,
            "deltas": {},
            "growing_summary": "Interface was not present in baseline snapshot",
        }

    elapsed = _parse_iso_seconds(
        base_row.get("timestamp"), target_row.get("timestamp")
    )

    deltas: Dict[str, float] = {}
    changes: List[str] = []
    saw_reset = False
    saw_growth = False

    for k in check_keys:
        prev_val = base_row.get(k)
        curr_val = target_row.get(k)
        if prev_val is None or curr_val is None:
            continue

        if curr_val < prev_val:
            # Counter was cleared or linecard restarted between snapshots.
            saw_reset = True
            diff = curr_val
            deltas[k] = diff
            if diff > 0:
                saw_growth = True
                changes.append(f"{k}=+{diff:g} (reset from {prev_val:g})")
        else:
            diff = curr_val - prev_val
            deltas[k] = diff
            if diff > 0:
                saw_growth = True
                changes.append(f"{k}=+{diff:g} ({prev_val:g} -> {curr_val:g})")

    if saw_growth:
        state = "GROWING"
    elif saw_reset:
        state = "RESET"
    else:
        state = "STABLE"

    return {
        "interface": target_row.get("interface", ""),
        "bundle": target_row.get("bundle", ""),
        "description": target_row.get("description", ""),
        "status_flag": target_row.get("status_flag", "OK"),
        "delta_state": state,
        "elapsed_seconds": elapsed,
        "deltas": deltas,
        "growing_summary": "; ".join(changes) if changes else "No counter increases",
    }


def compute_run_deltas(
    base_rows: Sequence[Mapping[str, Any]],
    target_rows: Sequence[Mapping[str, Any]],
    keys: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Compare all interfaces of `target_rows` against `base_rows` (indexed by
    interface name) and return `GROWING` interfaces sorted first so active
    faults appear at the top of the portal comparison view.
    """
    base_by_if = {r.get("interface"): r for r in base_rows if r.get("interface")}
    priority = {"GROWING": 0, "RESET": 1, "NEW": 2, "STABLE": 3}

    results = [
        compare_interface_rows(base_by_if.get(row.get("interface")), row, keys=keys)
        for row in target_rows
    ]
    results.sort(key=lambda item: (priority.get(item["delta_state"], 9), item["interface"]))
    return results
