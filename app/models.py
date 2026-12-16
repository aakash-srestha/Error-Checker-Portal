"""
app/models.py
=============

SQLAlchemy models for the portal and the Admin Panel.

Table overview
--------------
User               - portal / admin accounts (hashed passwords only)
Device             - Juniper devices that have been queried
CollectionRun      - one "Run" click: who, which device, when, outcome
InterfaceSnapshot  - one normalized row per interface per run (the data)
ColumnConfig       - Admin: which columns are visible, order, labels
ThresholdSetting   - Admin: status-flag thresholds per counter
RegionMapping      - Admin: site code -> region name (klpr -> Kathmandu)
SheetTarget        - Admin: Google Sheet ID / tab name (single row)
AuditLog           - who changed what (admin edits, device queries)

Design note
-----------
Counters are stored in a JSON column (`InterfaceSnapshot.counters`) keyed by
the column keys from collector.normalizer ("input-error-list.input-errors").
Adding a new counter to FIELD_GROUPS therefore needs NO database migration.
Meta fields that are filtered/sorted often (device, interface, bundle,
status_flag, timestamp) are real indexed columns.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from collector.normalizer import ThresholdRule


def utcnow() -> datetime:
    """Timezone-aware UTC now; used as column default."""
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
class User(UserMixin, db.Model):
    """
    Portal user. `is_admin` grants access to the Admin Panel.

    Passwords are stored as salted hashes (werkzeug scrypt/pbkdf2). The
    jumphost/device passwords are NEVER stored here - only the portal login.
    """

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    # Default jumphost username for this portal user (e.g. aakash.shrestha1)
    jumphost_username = db.Column(db.String(80))
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)
    last_login = db.Column(db.DateTime(timezone=True))

    def set_password(self, raw: str) -> None:
        """Hash and store a new portal password."""
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw: str) -> bool:
        """Constant-time comparison against the stored hash."""
        return check_password_hash(self.password_hash, raw)

    @property
    def is_active(self) -> bool:  # Flask-Login hook: disabled users cannot log in
        return bool(self.active)


# ---------------------------------------------------------------------------
# Collected data
# ---------------------------------------------------------------------------
class Device(db.Model):
    """A Juniper device that has been queried at least once."""

    __tablename__ = "devices"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), unique=True, nullable=False, index=True)
    hostname = db.Column(db.String(128))
    region = db.Column(db.String(64))
    last_polled = db.Column(db.DateTime(timezone=True))

    runs = db.relationship("CollectionRun", back_populates="device", lazy="dynamic")


class CollectionRun(db.Model):
    """
    One collection execution against one device.

    status: RUNNING | SUCCESS | PARTIAL (some interfaces failed) | FAILED
    sheet_status records whether the Google Sheets append worked, so a
    sheet outage never hides data that is safely in the DB.
    """

    __tablename__ = "collection_runs"

    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.Integer, db.ForeignKey("devices.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    started_at = db.Column(db.DateTime(timezone=True), default=utcnow, index=True)
    finished_at = db.Column(db.DateTime(timezone=True))
    status = db.Column(db.String(16), default="RUNNING", nullable=False)
    message = db.Column(db.Text)
    interface_count = db.Column(db.Integer, default=0)
    sheet_status = db.Column(db.String(255))

    device = db.relationship("Device", back_populates="runs")
    user = db.relationship("User")
    snapshots = db.relationship(
        "InterfaceSnapshot", back_populates="run", cascade="all, delete-orphan"
    )


class InterfaceSnapshot(db.Model):
    """
    One normalized interface row (output of normalizer.normalize_interface).

    `to_row()` rebuilds the flat dict used by the portal table and the sheet.
    """

    __tablename__ = "interface_snapshots"
    __table_args__ = (
        db.Index("ix_snap_dev_if_ts", "device_id", "interface", "timestamp"),
    )

    id = db.Column(db.Integer, primary_key=True)
    run_id = db.Column(db.Integer, db.ForeignKey("collection_runs.id"), nullable=False, index=True)
    device_id = db.Column(db.Integer, db.ForeignKey("devices.id"), nullable=False)
    timestamp = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    hostname = db.Column(db.String(128))
    region = db.Column(db.String(64), index=True)
    bundle = db.Column(db.String(32), index=True)
    interface = db.Column(db.String(64), nullable=False)
    description = db.Column(db.String(255))
    admin_status = db.Column(db.String(16))
    oper_status = db.Column(db.String(16))
    status_flag = db.Column(db.String(8), index=True)
    status_reasons = db.Column(db.JSON, default=list)
    raw_error_match = db.Column(db.Text)
    counters = db.Column(db.JSON, default=dict)   # {"group.field": value|None}

    run = db.relationship("CollectionRun", back_populates="snapshots")
    device = db.relationship("Device")

    @classmethod
    def from_row(cls, row: Dict[str, Any], run: "CollectionRun") -> "InterfaceSnapshot":
        """
        Build a snapshot from a normalizer row dict.

        Counter keys are recognised by the "." they contain; everything else
        maps onto a real column.
        """
        counters = {k: v for k, v in row.items() if "." in k and not k.startswith("_")}
        return cls(
            run=run,
            device_id=run.device_id,
            timestamp=datetime.fromisoformat(row["timestamp"]),
            hostname=row.get("hostname"),
            region=row.get("region"),
            bundle=row.get("bundle") or None,
            interface=row["interface"],
            description=row.get("description"),
            admin_status=row.get("_admin_status"),
            oper_status=row.get("_oper_status"),
            status_flag=row.get("status_flag"),
            status_reasons=row.get("_status_reasons") or [],
            raw_error_match=row.get("raw_error_match"),
            counters=counters,
        )

    def to_row(self) -> Dict[str, Any]:
        """Flat dict keyed by column key (inverse of `from_row`)."""
        row: Dict[str, Any] = {
            "timestamp": self.timestamp.isoformat(timespec="seconds") if self.timestamp else "",
            "device": self.device.name if self.device else "",
            "hostname": self.hostname,
            "region": self.region,
            "bundle": self.bundle or "",
            "interface": self.interface,
            "description": self.description,
            "status_flag": self.status_flag,
            "raw_error_match": self.raw_error_match,
            "_status_reasons": self.status_reasons or [],
            "_admin_status": self.admin_status,
            "_oper_status": self.oper_status,
        }
        row.update(self.counters or {})
        return row


# ---------------------------------------------------------------------------
# Admin-managed settings
# ---------------------------------------------------------------------------
class ColumnConfig(db.Model):
    """
    One portal/sheet column. Admin edits `label`, `position`, `visible`.

    `group` lets the admin toggle a whole field group (e.g. hide all
    ethernet-fec-statistics columns) in one click.
    """

    __tablename__ = "column_config"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(128), unique=True, nullable=False)
    label = db.Column(db.String(128), nullable=False)
    group = db.Column(db.String(64), nullable=False, default="meta")
    position = db.Column(db.Integer, nullable=False, default=0)
    visible = db.Column(db.Boolean, nullable=False, default=True)


class ThresholdSetting(db.Model):
    """Persisted form of collector.normalizer.ThresholdRule."""

    __tablename__ = "threshold_settings"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(128), unique=True, nullable=False)
    warn = db.Column(db.Float)
    alert = db.Column(db.Float)
    enabled = db.Column(db.Boolean, default=True, nullable=False)

    def to_rule(self) -> ThresholdRule:
        return ThresholdRule(self.key, self.warn, self.alert, self.enabled)


class RegionMapping(db.Model):
    """Hostname site code -> human region name."""

    __tablename__ = "region_mappings"

    id = db.Column(db.Integer, primary_key=True)
    site_code = db.Column(db.String(32), unique=True, nullable=False)
    region_name = db.Column(db.String(64), nullable=False)


class SheetTarget(db.Model):
    """
    Google Sheets destination (single-row table, id=1).

    publisher: "gspread" (service account) or "webhook" (Apps Script URL).
    The service-account JSON path / webhook URL stay in config/env; only
    non-secret targeting lives in the DB.
    """

    __tablename__ = "sheet_target"

    id = db.Column(db.Integer, primary_key=True)
    spreadsheet_id = db.Column(db.String(128), nullable=False, default="")
    worksheet_name = db.Column(db.String(100), nullable=False, default="BNG_Error_Log")
    publisher = db.Column(db.String(16), nullable=False, default="gspread")
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    # Sheet columns follow the portal's visible columns, unless this is True.
    all_columns = db.Column(db.Boolean, nullable=False, default=False)
    last_status = db.Column(db.String(255))
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AuditLog(db.Model):
    """Append-only record of admin changes and device queries (no secrets)."""

    __tablename__ = "audit_log"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(64), nullable=False)
    detail = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, index=True)

    user = db.relationship("User")


# ---------------------------------------------------------------------------
# Query helpers used by views and the collection service
# ---------------------------------------------------------------------------
def visible_columns() -> List[ColumnConfig]:
    """Visible columns in admin-defined order."""
    return (ColumnConfig.query.filter_by(visible=True)
            .order_by(ColumnConfig.position, ColumnConfig.id).all())


def threshold_rules() -> List[ThresholdRule]:
    """All thresholds as ThresholdRule objects for the normalizer."""
    return [t.to_rule() for t in ThresholdSetting.query.all()]


def region_map() -> Dict[str, str]:
    """{site_code: region_name} for detect_region()."""
    return {r.site_code.lower(): r.region_name for r in RegionMapping.query.all()}


def sheet_target() -> SheetTarget:
    """Return the single SheetTarget row, creating it if missing."""
    target = db.session.get(SheetTarget, 1)
    if target is None:
        target = SheetTarget(id=1)
        db.session.add(target)
        db.session.commit()
    return target


def audit(user: Optional[User], action: str, detail: str = "") -> None:
    """Add an audit entry to the current session (caller commits)."""
    db.session.add(AuditLog(user_id=user.id if user else None, action=action, detail=detail))
