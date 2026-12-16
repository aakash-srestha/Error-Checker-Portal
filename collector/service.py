"""
collector/service.py
====================

End-to-end collection pipeline that ties together:
    1. Device name validation (prevents command/host injection from the form)
    2. JumphostProvider.open_device_session() (swappable SSH / future OAuth)
    3. JuniperClient.collect()                (descriptions + extensive JSON)
    4. normalizer.normalize_collection()      (counters, region, Status Flag)
    5. SQLAlchemy persistence                 (Device, CollectionRun, snapshots)
    6. publishers.gsheets.publish_rows()      (Google Sheets append)

Credential handling
-------------------
`jumphost_creds` and `device_creds` are wiped in a `finally` block as soon as
the SSH session closes, before database or Google Sheets I/O even runs. Even if
a downstream exception occurs, passwords have already been cleared from the
credential objects.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from flask import current_app

from app.extensions import db
from app.models import (
    CollectionRun,
    ColumnConfig,
    Device,
    InterfaceSnapshot,
    User,
    audit,
    region_map,
    sheet_target,
    threshold_rules,
    utcnow,
    visible_columns,
)
from collector.jumphost_provider import (
    Credentials,
    JumphostError,
    JumphostProvider,
    get_provider,
)
from collector.juniper_client import JuniperClient
from collector.normalizer import all_columns, normalize_collection
from publishers.gsheets import PublishError, publish_rows

log = logging.getLogger(__name__)

# Strict hostname / IPv4 allow-pattern for device names typed in the portal.
# Blocks whitespace, shell metacharacters, flags ("-oProxyCommand=..."), etc.
_DEVICE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,126}$")


class InvalidDeviceName(ValueError):
    """Raised when the portal receives an unsafe or empty device name."""


def validate_device_name(raw: str) -> str:
    """
    Validate and trim a user-entered Juniper device hostname or IP.

    Raises:
        InvalidDeviceName: if empty, starts with '-', or contains unsafe chars.
    """
    name = (raw or "").strip()
    if not _DEVICE_NAME_RE.match(name):
        raise InvalidDeviceName(
            "Device name must contain only letters, digits, '.', '_', or '-'."
        )
    return name


def _sheet_columns(all_cols: bool) -> List[Tuple[str, str]]:
    """
    Return ordered `(key, label)` pairs for Google Sheets output.

    When `all_cols` is True, uses the canonical `all_columns()` order so
    reordering columns for the web portal does not alter the Google Sheet.
    """
    if all_cols:
        return [(c["key"], c["label"]) for c in all_columns()]
    return [(c.key, c.label) for c in visible_columns()]


def run_collection(
    *,
    device_name: str,
    jumphost_creds: Credentials,
    device_creds: Optional[Credentials] = None,
    user: Optional[User] = None,
    bulk: bool = False,
    only_interfaces: Optional[Iterable[str]] = None,
    provider: Optional[JumphostProvider] = None,
) -> CollectionRun:
    """
    Execute one full extraction run and persist results to DB + Google Sheets.

    Args:
        device_name:     Hostname/IP of the Juniper router entered by the user.
        jumphost_creds:  Per-request credentials for the jumphost (never stored).
        device_creds:    Optional separate device credentials; defaults to
                         reusing `jumphost_creds`.
        user:            Logged-in portal `User` who triggered the query.
        bulk:            If True, run one `show interfaces extensive` instead
                         of per-interface queries.
        only_interfaces: Optional subset of interface names to query.
        provider:        Optional explicit `JumphostProvider` (used by tests/demo).

    Returns:
        The committed `CollectionRun` ORM instance (with `.snapshots` populated).

    Raises:
        InvalidDeviceName: before opening any DB run if `device_name` is invalid.
        JumphostError:     re-raised AFTER recording a FAILED `CollectionRun`
                           in the database so operators have an audit trail.
    """
    clean_name = validate_device_name(device_name)
    cfg = current_app.config

    # 1. Upsert Device record and open a RUNNING CollectionRun + audit entry.
    device = Device.query.filter_by(name=clean_name).first()
    if device is None:
        device = Device(name=clean_name)
        db.session.add(device)
        db.session.flush()

    run = CollectionRun(device=device, user=user, status="RUNNING")
    db.session.add(run)
    audit(user, "collect.start", f"device={clean_name} bulk={bulk}")
    db.session.commit()

    active_provider = provider or get_provider(cfg)

    # 2. SSH / Broker phase. Credentials are wiped immediately on exit.
    try:
        with active_provider.open_device_session(
            clean_name, jumphost_creds, device_creds
        ) as session:
            client = JuniperClient(session)
            collection = client.collect(bulk=bulk, only=only_interfaces)
    except JumphostError as exc:
        run.status = "FAILED"
        run.finished_at = utcnow()
        run.message = str(exc)
        audit(user, "collect.failed", f"device={clean_name} reason={exc}")
        db.session.commit()
        raise
    except Exception as exc:
        run.status = "FAILED"
        run.finished_at = utcnow()
        run.message = f"Unexpected collection error: {type(exc).__name__}"
        db.session.commit()
        raise
    finally:
        jumphost_creds.wipe()
        if device_creds is not None:
            device_creds.wipe()

    # 3. Normalize against live admin thresholds and region mappings.
    now = utcnow()
    rows: List[Dict[str, Any]] = normalize_collection(
        collection,
        rules=threshold_rules(),
        region_map=region_map(),
        timestamp=now,
    )

    # 4. Persist snapshots and update Device metadata.
    had_port_errors = False
    for row in rows:
        if row.get("_collection_error"):
            had_port_errors = True
        db.session.add(InterfaceSnapshot.from_row(row, run))

    device.hostname = collection.hostname or clean_name
    device.region = rows[0]["region"] if rows else device.region
    device.last_polled = now

    run.interface_count = len(rows)
    run.status = "PARTIAL" if had_port_errors else "SUCCESS"
    if not rows:
        # Connected fine but nothing matched: never report this as SUCCESS.
        run.status = "FAILED"
        run.message = ("No physical interfaces were collected ("
                       f"{collection.notes or 'no description data'}). Check the "
                       "interface filter and that the device returned interfaces "
                       "with ge-/xe-/et-/ae names.")
    run.finished_at = utcnow()

    # 5. Publish to Google Sheets if enabled in the Admin Panel.
    target = sheet_target()
    if not target.enabled:
        run.sheet_status = "DISABLED in Admin Panel"
    else:
        try:
            status_msg = publish_rows(
                rows,
                columns=_sheet_columns(target.all_columns),
                publisher=target.publisher,
                spreadsheet_id=target.spreadsheet_id,
                worksheet_name=target.worksheet_name,
                credentials_file=cfg.get("GSHEET_CREDENTIALS_FILE", ""),
                credentials_json=cfg.get("GSHEET_CREDENTIALS_JSON", ""),
                webhook_url=cfg.get("GOOGLE_APPS_SCRIPT_WEBHOOK_URL", ""),
                webhook_token=cfg.get("GOOGLE_APPS_SCRIPT_WEBHOOK_TOKEN", ""),
            )
            run.sheet_status = status_msg
            target.last_status = status_msg
        except PublishError as exc:
            err_msg = f"ERROR: {exc}"
            log.warning("Google Sheets publish failed for run=%s: %s", run.id, exc)
            run.sheet_status = err_msg
            target.last_status = err_msg

    audit(
        user,
        "collect.finish",
        f"device={clean_name} status={run.status} rows={len(rows)} sheet={run.sheet_status}",
    )
    db.session.commit()
    return run
