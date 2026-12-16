"""Offline unit tests for collector.delta snapshot comparison."""

from collector.delta import compute_run_deltas


def test_growing_stable_reset_and_new():
    base = [
        {
            "timestamp": "2026-12-15T10:00:00+00:00",
            "interface": "et-0/0/0",
            "bundle": "ae21",
            "description": "WAN_0",
            "status_flag": "WARN",
            "ethernet-mac-statistics.input-crc-errors": 12,
            "output-error-list.output-drops": 1000,
        },
        {
            "timestamp": "2026-12-15T10:00:00+00:00",
            "interface": "et-0/0/1",
            "bundle": "ae21",
            "description": "WAN_1",
            "status_flag": "WARN",
            "ethernet-mac-statistics.input-crc-errors": 50,
            "output-error-list.output-drops": 200,
        },
        {
            "timestamp": "2026-12-15T10:00:00+00:00",
            "interface": "et-0/0/2",
            "bundle": "ae8",
            "description": "CLEARED_PORT",
            "status_flag": "OK",
            "ethernet-mac-statistics.input-crc-errors": 900,
        },
    ]

    target = [
        # Stable: still 50 CRCs and 200 drops (historical error, not active)
        {
            "timestamp": "2026-12-15T10:05:00+00:00",
            "interface": "et-0/0/1",
            "bundle": "ae21",
            "description": "WAN_1",
            "status_flag": "WARN",
            "ethernet-mac-statistics.input-crc-errors": 50,
            "output-error-list.output-drops": 200,
        },
        # Growing: CRCs jumped from 12 -> 29
        {
            "timestamp": "2026-12-15T10:05:00+00:00",
            "interface": "et-0/0/0",
            "bundle": "ae21",
            "description": "WAN_0",
            "status_flag": "WARN",
            "ethernet-mac-statistics.input-crc-errors": 29,
            "output-error-list.output-drops": 1000,
        },
        # Reset: cleared to 0 after 900
        {
            "timestamp": "2026-12-15T10:05:00+00:00",
            "interface": "et-0/0/2",
            "bundle": "ae8",
            "description": "CLEARED_PORT",
            "status_flag": "OK",
            "ethernet-mac-statistics.input-crc-errors": 0,
        },
        # Newly turned up port
        {
            "timestamp": "2026-12-15T10:05:00+00:00",
            "interface": "et-0/0/3",
            "bundle": "",
            "description": "NEW_LINK",
            "status_flag": "OK",
            "ethernet-mac-statistics.input-crc-errors": 0,
        },
    ]

    diffs = compute_run_deltas(base, target)
    # GROWING must sort to index 0 automatically
    assert [d["delta_state"] for d in diffs] == ["GROWING", "RESET", "NEW", "STABLE"]
    assert diffs[0]["interface"] == "et-0/0/0"
    assert diffs[0]["elapsed_seconds"] == 300.0
    assert "+17 (12 -> 29)" in diffs[0]["growing_summary"]
