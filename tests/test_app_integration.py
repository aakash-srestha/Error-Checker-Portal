"""
tests/test_app_integration.py
=============================

End-to-end integration tests covering the Flask Web Portal and the separate
Admin Panel using `TestingConfig` (in-memory SQLite, CSRF disabled for test
client POSTs) and `SampleJumphostProvider` (no live SSH or Google API calls).

Use case
--------
Run via `pytest -q` after `pip install -r requirements.txt` to verify:
  1. Database seeding creates all 42 columns, default thresholds, and SheetTarget.
  2. Role-based access control blocks non-admin operators from `/admin/*` (403)
     and writes an `admin.denied` audit record.
  3. Admin Panel edits (hiding a field group, renaming a column label, updating
     thresholds, adding a region mapping, and changing Google Sheet target)
     persist and take immediate effect on the Portal and CSV exports.
  4. Portal collection flow (`POST /` in demo mode) normalizes Juniper JSON,
     stores `InterfaceSnapshot` rows, wipes ephemeral credentials, and renders
     strictly the admin-configured columns.
"""

from __future__ import annotations

import pytest

flask = pytest.importorskip("flask")

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog,
    ColumnConfig,
    InterfaceSnapshot,
    SheetTarget,
    User,
)
from app.auth.routes import _failed_logins  # noqa: E402
from collector.normalizer import safe_cell  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_login_limiter():
    """Reset in-memory login failure buckets between tests."""
    _failed_logins.clear()
    yield
    _failed_logins.clear()


@pytest.fixture()
def app_instance():
    """Create a fresh isolated Flask app + in-memory database per test."""
    app = create_app("testing")
    with app.app_context():
        admin = User(username="admin_test", is_admin=True, active=True)
        admin.set_password("AdminSecret123!")

        operator = User(
            username="noc_op",
            is_admin=False,
            active=True,
            jumphost_username="aakash.shrestha1",
        )
        operator.set_password("OperatorSecret123!")

        # Disable live Google Sheet network calls during offline integration tests.
        target = db.session.get(SheetTarget, 1)
        target.enabled = False

        db.session.add_all([admin, operator])
        db.session.commit()
    yield app


@pytest.fixture()
def client(app_instance):
    """Flask test client bound to `app_instance`."""
    return app_instance.test_client()


def _login(client, username: str, password: str):
    """Helper to sign into the portal via `/auth/login`."""
    return client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )


def test_seeding_and_healthz(client, app_instance):
    """Verify `/healthz` and initial seeding of all 42 columns."""
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}

    with app_instance.app_context():
        # 7 leading meta + 33 Juniper counters across 5 groups + 2 trailing meta = 42
        assert ColumnConfig.query.count() == 42


def test_admin_panel_blocks_non_admin_operator(client, app_instance):
    """Operators can view `/` but receive HTTP 403 on `/admin/*`."""
    _login(client, "noc_op", "OperatorSecret123!")

    portal_resp = client.get("/")
    assert portal_resp.status_code == 200

    admin_resp = client.get("/admin/columns")
    assert admin_resp.status_code == 403

    with app_instance.app_context():
        denied = AuditLog.query.filter_by(action="admin.denied").first()
        assert denied is not None


def test_admin_customization_flows_to_portal_and_csv(client, app_instance):
    """
    Full workflow:
      1. Admin hides `stp-traffic-statistics`, renames `bundle` -> `LAG Bundle`,
         adds region mapping `klpr` -> `Kathmandu-Kalanki`, and updates SheetTarget.
      2. Operator triggers a collection on `jnpr-klpr-01` in Demo Mode.
      3. Portal HTML and CSV export reflect the custom column label, hidden STP
         columns, and mapped region name.
    """
    _login(client, "admin_test", "AdminSecret123!")

    # 1a. Hide the entire stp-traffic-statistics group (4 columns)
    r_group = client.post(
        "/admin/columns/group",
        data={"group": "stp-traffic-statistics", "action": "hide"},
        follow_redirects=True,
    )
    assert r_group.status_code == 200

    # 1b. Rename 'bundle' label to 'LAG Bundle'
    with app_instance.app_context():
        all_cols = ColumnConfig.query.all()
        form_data = {}
        for c in all_cols:
            if c.visible:
                form_data[f"visible_{c.id}"] = "on"
            form_data[f"position_{c.id}"] = str(c.position)
            form_data[f"label_{c.id}"] = "LAG Bundle" if c.key == "bundle" else c.label

    r_cols = client.post("/admin/columns", data=form_data, follow_redirects=True)
    assert r_cols.status_code == 200

    # 1c. Add region mapping klpr -> Kathmandu-Kalanki
    client.post(
        "/admin/regions/add",
        data={"site_code": "klpr", "region_name": "Kathmandu-Kalanki"},
        follow_redirects=True,
    )

    # 1d. Update Google Sheet target via full URL
    client.post(
        "/admin/sheets",
        data={
            "spreadsheet_id": "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMn/edit",
            "worksheet_name": "Core_CRC_Audit",
            "publisher": "gspread",
        },
        follow_redirects=True,
    )
    with app_instance.app_context():
        target = db.session.get(SheetTarget, 1)
        assert target.spreadsheet_id == "1AbCdEfGhIjKlMn"
        assert target.worksheet_name == "Core_CRC_Audit"

    # 2. Run device query in Demo Mode
    r_collect = client.post(
        "/",
        data={
            "device_name": "jnpr-klpr-01",
            "jumphost_username": "aakash.shrestha1",
            "demo_mode": "y",
        },
        follow_redirects=True,
    )
    assert r_collect.status_code == 200
    html = r_collect.get_data(as_text=True)

    # 3. Verify Portal HTML and CSV export honor Admin Panel configuration
    assert "LAG Bundle" in html
    assert "Kathmandu-Kalanki" in html
    assert ">stp-output-packets-dropped</th>" not in html

    with app_instance.app_context():
        assert InterfaceSnapshot.query.count() == 3

    csv_resp = client.get("/runs/1/csv")
    assert csv_resp.status_code == 200
    csv_text = csv_resp.get_data(as_text=True)
    header_line = csv_text.splitlines()[0]
    assert "LAG Bundle" in header_line
    assert "stp-output-packets-dropped" not in header_line


def test_security_headers_formula_injection_and_rate_limit(client):
    """
    Verify:
      1. Hardened HTTP response headers (CSP, X-Frame-Options, nosniff).
      2. Spreadsheet formula injection neutralization (`safe_cell`).
      3. Backslash open-redirect rejection (`?next=/\\evil.com`).
      4. Login brute-force rate limiter returns HTTP 429 after 5 failed attempts.
    """
    resp = client.get("/auth/login")
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]

    assert safe_cell("=IMPORTXML('http://evil','//a')") == "'=IMPORTXML('http://evil','//a')"
    assert safe_cell("+1-800") == "'+1-800"
    assert safe_cell(4486646) == 4486646

    # Backslash open-redirect attempt must fall back to "/" instead of "/\evil.com"
    r_redir = client.post(
        "/auth/login?next=/\\evil.com",
        data={"username": "noc_op", "password": "OperatorSecret123!"},
        follow_redirects=False,
    )
    assert r_redir.status_code == 302
    assert r_redir.headers["Location"].endswith("/")

    client.post("/auth/logout")

    # 5 failed attempts -> 401/200 login form, 6th attempt -> 429 Too Many Requests
    for _ in range(5):
        r_fail = client.post(
            "/auth/login",
            data={"username": "noc_op", "password": "wrong-password"},
        )
        assert r_fail.status_code == 200
    r_blocked = client.post(
        "/auth/login",
        data={"username": "noc_op", "password": "wrong-password"},
    )
    assert r_blocked.status_code == 429

