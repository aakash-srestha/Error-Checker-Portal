"""Offline unit tests for publishers.gsheets and collector.service helpers."""

import json
from unittest.mock import patch

from collector.normalizer import all_columns
from config import normalize_database_url
from publishers.gsheets import (
    PublishError,
    build_sheet_payload,
    clean_spreadsheet_id,
    publish_rows,
)
from tests.test_normalizer import _rows


def test_clean_spreadsheet_id():
    url = "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789EXAMPLE/edit#gid=0"
    assert clean_spreadsheet_id(url) == "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789EXAMPLE"
    assert clean_spreadsheet_id("  abc-123_XYZ  ") == "abc-123_XYZ"


def test_build_sheet_payload_projection():
    rows = _rows()
    cols = [("interface", "Port"), ("bundle", "LAG"), ("status_flag", "Health")]
    headers, matrix = build_sheet_payload(rows, cols)
    assert headers == ["Port", "LAG", "Health"]
    assert len(matrix) == 3
    assert matrix[0][0] == "et-0/0/0"
    assert matrix[0][1] == "ae21"


def test_webhook_publish_mock():
    rows = _rows()
    cols = [(c["key"], c["label"]) for c in all_columns()[:5]]

    class FakeResp:
        def read(self):
            return json.dumps({"status": "ok", "appended_rows": len(rows)}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    with patch("publishers.gsheets.urlrequest.urlopen", return_value=FakeResp()) as m:
        msg = publish_rows(
            rows,
            columns=cols,
            publisher="webhook",
            spreadsheet_id="",
            worksheet_name="BNG_Error_Log",
            webhook_url="https://script.google.com/macros/s/test/exec",
        )
        assert "appended 3 row(s) via webhook" in msg
        sent = json.loads(m.call_args[0][0].data.decode())
        assert sent["worksheet_name"] == "BNG_Error_Log"
        assert sent["headers"] == [label for _, label in cols]


def test_missing_credentials_raises_publish_error():
    rows = _rows()
    cols = [("interface", "Interface")]
    try:
        publish_rows(
            rows,
            columns=cols,
            publisher="gspread",
            spreadsheet_id="1AbCdEfGhIjKlMn",
            worksheet_name="Tab1",
            credentials_file="nonexistent_sa.json",
        )
        raise AssertionError("Expected PublishError")
    except PublishError as exc:
        assert "not found" in str(exc)


def test_render_database_url_normalization_and_inline_json_creds():
    assert (
        normalize_database_url("postgres://u:p@db.render.com:5432/crc", "sqlite:///x.db")
        == "postgresql+psycopg://u:p@db.render.com:5432/crc"
    )
    assert (
        normalize_database_url("postgresql://u:p@db.render.com:5432/crc", "sqlite:///x.db")
        == "postgresql+psycopg://u:p@db.render.com:5432/crc"
    )
    assert normalize_database_url("", "sqlite:///x.db") == "sqlite:///x.db"

    rows = _rows()
    try:
        publish_rows(
            rows,
            columns=[("interface", "Interface")],
            publisher="gspread",
            spreadsheet_id="1AbCdEfGhIjKlMn",
            worksheet_name="Tab1",
            credentials_json="{not-valid-json",
        )
        raise AssertionError("Expected PublishError for malformed GSHEET_CREDENTIALS_JSON")
    except PublishError as exc:
        assert "GSHEET_CREDENTIALS_JSON" in str(exc)

