"""Offline tests for collector.normalizer."""

from tests.test_parser import FakeSession
from collector.juniper_client import JuniperClient
from collector.normalizer import (
    ThresholdRule, all_columns, detect_region, evaluate_status,
    normalize_collection, project_row,
)


def _rows():
    return normalize_collection(JuniperClient(FakeSession()).collect(),
                                region_map={"klpr": "Kathmandu-Lalitpur"})


def test_region():
    assert detect_region("jnpr-klpr-01") == "KLPR"
    assert detect_region("jnpr-klpr-01", {"klpr": "KTM"}) == "KTM"
    assert detect_region("weird") == "UNKNOWN"


def test_row_shape_and_status():
    rows = _rows()
    r = rows[0]
    assert r["bundle"] == "ae21" and r["region"] == "Kathmandu-Lalitpur"
    assert r["ethernet-fec-statistics.fec_ccw_count"] == 8812
    # input-crc-errors=12 (warn 1, alert 100) -> at least WARN
    assert r["status_flag"] in ("WARN", "ALERT")
    keys = [c["key"] for c in all_columns()]
    assert len(project_row(r, keys)) == len(keys)


def test_down_and_error():
    s, _ = evaluate_status({"_admin_status": "up", "_oper_status": "down"}, [])
    assert s == "DOWN"
    s, _ = evaluate_status({"_collection_error": "timeout"}, [])
    assert s == "ERROR"
    s, _ = evaluate_status({"x": 5}, [ThresholdRule("x", warn=1, alert=5)])
    assert s == "ALERT"
