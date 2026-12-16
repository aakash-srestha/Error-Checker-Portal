"""
app/admin/routes.py
===================

Separate Admin Panel (`/admin/*`) controlling portal presentation, health logic,
Google Sheets publication, region resolution, and portal accounts.

Authorization architecture
--------------------------
`@bp.before_request` runs `_enforce_admin()` BEFORE every view in this blueprint.
Unlike per-route decorators that could be accidentally omitted on a future
endpoint, a blueprint-level guard guarantees that 100% of `/admin/*` URLs are
admin-only:
  * Unauthenticated visitor -> redirected to `/auth/login?next=...`
  * Logged-in non-admin     -> logged in `AuditLog` (`admin.denied`) + HTTP 403

Capabilities implemented
------------------------
1. Columns & Field Groups (`/admin/columns`)
   - Toggle visibility, change display order (`position`), and edit header
     `label` for every meta and Juniper counter column.
   - Show or hide an entire field group (`input-error-list`,
     `output-error-list`, `stp-traffic-statistics`, `ethernet-fec-statistics`,
     `ethernet-mac-statistics`, `meta`) in one action.
   - Reset labels, visibility, and order back to factory defaults.

2. Status Flag Thresholds (`/admin/thresholds`)
   - Edit `warn`, `alert`, and `enabled` for every counter rule.
   - Add rules for counters that do not have a default threshold yet.
   - Optionally re-evaluate already stored `InterfaceSnapshot` rows so tuning
     changes are reflected immediately in historical portal tables.

3. Google Sheets & Region Mappings (`/admin/sheets`)
   - Edit Spreadsheet ID (or paste a full `docs.google.com/spreadsheets/d/...`
     URL), Worksheet Tab Name, Publisher transport (`gspread` vs `webhook`),
     enable/disable switch, and visible-only vs all-columns export mode.
   - Test connectivity by publishing the latest run (or a diagnostic row).
   - Add/remove hostname site-code -> Region mappings (e.g. `klpr` -> `Kathmandu`).

4. Users & Audit Log (`/admin/users`)
   - Create portal operator/admin accounts, toggle active/admin flags, reset
     portal passwords (never jumphost SSH passwords), and inspect `AuditLog`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user

from app.extensions import db
from app.models import (
    AuditLog,
    CollectionRun,
    ColumnConfig,
    InterfaceSnapshot,
    RegionMapping,
    ThresholdSetting,
    User,
    audit,
    sheet_target,
    threshold_rules,
    visible_columns,
)
from collector.normalizer import (
    DEFAULT_THRESHOLDS,
    all_columns,
    counter_key,
    evaluate_status,
)
from collector.parser import FIELD_GROUPS
from publishers.gsheets import PublishError, clean_spreadsheet_id, publish_rows

bp = Blueprint("admin", __name__, url_prefix="/admin")


# ---------------------------------------------------------------------------
# Blueprint-wide admin-only gate
# ---------------------------------------------------------------------------
@bp.before_request
def _enforce_admin():
    """
    Block every `/admin/*` request unless the session belongs to an active
    administrator.
    """
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login", next=request.full_path))
    if not current_user.is_admin:
        audit(current_user, "admin.denied", f"path={request.path}")
        db.session.commit()
        abort(403)
    return None


def _parse_optional_float(raw: Optional[str]) -> Optional[float]:
    """
    Convert a form number field into `float` or `None` when left blank.

    Raises `ValueError` on non-numeric text so the view can flash a clean
    validation error rather than crashing.
    """
    text = (raw or "").strip()
    if not text:
        return None
    val = float(text)
    if val < 0:
        raise ValueError("Threshold values cannot be negative.")
    return val


# ---------------------------------------------------------------------------
# 1. Overview dashboard
# ---------------------------------------------------------------------------
@bp.get("/")
def dashboard():
    """
    High-level Admin Panel landing page summarizing current configuration state
    and recent audit activity.
    """
    total_cols = ColumnConfig.query.count()
    vis_cols = ColumnConfig.query.filter_by(visible=True).count()
    active_rules = ThresholdSetting.query.filter_by(enabled=True).count()
    target = sheet_target()
    user_count = User.query.count()
    recent_audits = AuditLog.query.order_by(AuditLog.id.desc()).limit(15).all()

    return render_template(
        "admin/dashboard.html",
        active_tab="dashboard",
        total_cols=total_cols,
        vis_cols=vis_cols,
        active_rules=active_rules,
        target=target,
        user_count=user_count,
        recent_audits=recent_audits,
    )


# ---------------------------------------------------------------------------
# 2. Columns & Field Groups editor
# ---------------------------------------------------------------------------
@bp.route("/columns", methods=["GET", "POST"])
def columns():
    """
    View and bulk-update all portal/sheet columns (`visible`, `position`, `label`).

    Guarantees at least one column remains visible so an operator never sees an
    empty table by accident.
    """
    cols = ColumnConfig.query.order_by(ColumnConfig.position, ColumnConfig.id).all()

    if request.method == "POST":
        visible_count = 0
        for col in cols:
            is_vis = request.form.get(f"visible_{col.id}") == "on"
            if is_vis:
                visible_count += 1
            col.visible = is_vis

            label_raw = (request.form.get(f"label_{col.id}") or "").strip()
            if label_raw:
                col.label = label_raw[:128]

            pos_raw = (request.form.get(f"position_{col.id}") or "").strip()
            if pos_raw:
                try:
                    col.position = int(pos_raw)
                except ValueError:
                    pass

        if visible_count == 0:
            db.session.rollback()
            flash("At least one column must remain visible in the portal.", "danger")
            return redirect(url_for("admin.columns"))

        audit(current_user, "admin.columns_updated", f"visible={visible_count}/{len(cols)}")
        db.session.commit()
        flash(f"Saved column layout ({visible_count} visible).", "success")
        return redirect(url_for("admin.columns"))

    groups = ["meta"] + list(FIELD_GROUPS.keys())
    return render_template(
        "admin/columns.html",
        active_tab="columns",
        columns=cols,
        groups=groups,
    )


@bp.post("/columns/group")
def toggle_column_group():
    """
    One-click bulk show/hide for an entire Juniper field group (for example,
    hiding all 4 `stp-traffic-statistics` columns or enabling all 4
    `ethernet-fec-statistics` columns at once).
    """
    group_name = (request.form.get("group") or "").strip()
    action = (request.form.get("action") or "").strip()
    valid_groups = {"meta"} | set(FIELD_GROUPS.keys())

    if group_name not in valid_groups or action not in {"show", "hide"}:
        flash("Invalid field group or action.", "danger")
        return redirect(url_for("admin.columns"))

    make_visible = action == "show"
    ColumnConfig.query.filter_by(group=group_name).update({"visible": make_visible})

    # Safety check: never leave 0 visible columns total.
    if ColumnConfig.query.filter_by(visible=True).count() == 0:
        db.session.rollback()
        flash("Cannot hide that group because no visible columns would remain.", "danger")
        return redirect(url_for("admin.columns"))

    audit(current_user, "admin.group_toggled", f"group={group_name} visible={make_visible}")
    db.session.commit()
    flash(
        f"Group '{group_name}' {'shown' if make_visible else 'hidden'} in portal.",
        "success",
    )
    return redirect(url_for("admin.columns"))


@bp.post("/columns/reset")
def reset_columns():
    """
    Restore all column labels, display order, and visibility to the factory
    defaults defined in `collector.normalizer.all_columns()`.
    """
    by_key = {c.key: c for c in ColumnConfig.query.all()}
    for idx, spec in enumerate(all_columns()):
        col = by_key.get(spec["key"])
        if col is None:
            col = ColumnConfig(key=spec["key"], group=spec["group"])
            db.session.add(col)
        col.label = spec["label"]
        col.group = spec["group"]
        col.position = idx * 10
        col.visible = True

    audit(current_user, "admin.columns_reset", "")
    db.session.commit()
    flash("All columns reset to default order, labels, and visibility.", "info")
    return redirect(url_for("admin.columns"))


# ---------------------------------------------------------------------------
# 3. Status Flag Thresholds editor
# ---------------------------------------------------------------------------
def _all_counter_keys() -> List[str]:
    """Ordered list of every `<group>.<field>` counter key supported by parser."""
    return [
        counter_key(group, field)
        for group, fields in FIELD_GROUPS.items()
        for field in fields
    ]


def _recompute_stored_snapshots() -> int:
    """
    Re-evaluate `status_flag` and `status_reasons` across existing
    `InterfaceSnapshot` rows using the newly saved threshold rules.

    Use case:
        Lets an admin adjust a noisy `output-drops` threshold and immediately
        update the portal badges without re-polling every Juniper router.
    """
    rules = threshold_rules()
    snapshots = InterfaceSnapshot.query.all()
    for snap in snapshots:
        row = snap.to_row()
        status, reasons = evaluate_status(row, rules)
        snap.status_flag = status
        snap.status_reasons = reasons
    return len(snapshots)


@bp.route("/thresholds", methods=["GET", "POST"])
def thresholds():
    """
    Bulk-edit existing `ThresholdSetting` rules, add a rule for any counter not
    yet configured, and optionally recompute historical snapshots.
    """
    settings = ThresholdSetting.query.order_by(ThresholdSetting.key).all()
    configured_keys = {s.key for s in settings}
    available_keys = [k for k in _all_counter_keys() if k not in configured_keys]

    if request.method == "POST":
        try:
            for item in settings:
                item.enabled = request.form.get(f"enabled_{item.id}") == "on"
                warn_val = _parse_optional_float(request.form.get(f"warn_{item.id}"))
                alert_val = _parse_optional_float(request.form.get(f"alert_{item.id}"))
                if (
                    warn_val is not None
                    and alert_val is not None
                    and warn_val > alert_val
                ):
                    raise ValueError(
                        f"{item.key}: WARN ({warn_val:g}) cannot exceed ALERT ({alert_val:g})."
                    )
                item.warn = warn_val
                item.alert = alert_val

            # Optional new rule creation in the same form submission.
            new_key = (request.form.get("new_key") or "").strip()
            if new_key:
                if new_key not in set(_all_counter_keys()) or new_key in configured_keys:
                    raise ValueError(f"Invalid or duplicate counter key: {new_key}")
                new_warn = _parse_optional_float(request.form.get("new_warn"))
                new_alert = _parse_optional_float(request.form.get("new_alert"))
                if new_warn is None and new_alert is None:
                    raise ValueError("Provide at least a WARN or ALERT value for a new rule.")
                if (
                    new_warn is not None
                    and new_alert is not None
                    and new_warn > new_alert
                ):
                    raise ValueError("New rule WARN cannot exceed ALERT.")
                db.session.add(
                    ThresholdSetting(
                        key=new_key, warn=new_warn, alert=new_alert, enabled=True
                    )
                )
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return redirect(url_for("admin.thresholds"))

        recomputed = 0
        if request.form.get("recompute_existing") == "on":
            db.session.flush()
            recomputed = _recompute_stored_snapshots()

        audit(
            current_user,
            "admin.thresholds_updated",
            f"recomputed_snapshots={recomputed}",
        )
        db.session.commit()
        msg = "Thresholds saved."
        if recomputed:
            msg += f" Re-evaluated {recomputed} stored snapshot(s)."
        flash(msg, "success")
        return redirect(url_for("admin.thresholds"))

    return render_template(
        "admin/thresholds.html",
        active_tab="thresholds",
        settings=settings,
        available_keys=available_keys,
    )


@bp.post("/thresholds/reset")
def reset_thresholds():
    """Restore `ThresholdSetting` table to `DEFAULT_THRESHOLDS`."""
    ThresholdSetting.query.delete()
    for rule in DEFAULT_THRESHOLDS:
        db.session.add(
            ThresholdSetting(
                key=rule.key, warn=rule.warn, alert=rule.alert, enabled=rule.enabled
            )
        )
    audit(current_user, "admin.thresholds_reset", "")
    db.session.commit()
    flash("Thresholds reset to factory defaults.", "info")
    return redirect(url_for("admin.thresholds"))


# ---------------------------------------------------------------------------
# 4. Google Sheet Target & Region Mappings
# ---------------------------------------------------------------------------
@bp.route("/sheets", methods=["GET", "POST"])
def sheets():
    """
    Configure the Google Sheets destination (`spreadsheet_id`, `worksheet_name`,
    `publisher`, `enabled`, `all_columns`) and view Region mappings.
    """
    target = sheet_target()
    cfg = current_app.config

    if request.method == "POST":
        raw_sheet = (request.form.get("spreadsheet_id") or "").strip()
        tab_name = (request.form.get("worksheet_name") or "").strip() or "BNG_Error_Log"
        publisher = (request.form.get("publisher") or "gspread").strip().lower()

        if publisher not in {"gspread", "webhook"}:
            flash("Publisher must be 'gspread' or 'webhook'.", "danger")
            return redirect(url_for("admin.sheets"))

        target.spreadsheet_id = clean_spreadsheet_id(raw_sheet)
        target.worksheet_name = tab_name[:100]
        target.publisher = publisher
        target.enabled = request.form.get("enabled") == "on"
        target.all_columns = request.form.get("all_columns") == "on"

        audit(
            current_user,
            "admin.sheet_target_updated",
            f"id={target.spreadsheet_id} tab={target.worksheet_name} "
            f"mode={target.publisher} enabled={target.enabled}",
        )
        db.session.commit()
        flash("Google Sheets target configuration saved.", "success")
        return redirect(url_for("admin.sheets"))

    sa_path = Path(cfg.get("GSHEET_CREDENTIALS_FILE", "service_account.json"))
    sa_ready = sa_path.is_file() or bool((cfg.get("GSHEET_CREDENTIALS_JSON") or "").strip())
    regions = RegionMapping.query.order_by(RegionMapping.site_code).all()

    return render_template(
        "admin/sheets.html",
        active_tab="sheets",
        target=target,
        sa_exists=sa_ready,
        sa_name="GSHEET_CREDENTIALS_JSON" if cfg.get("GSHEET_CREDENTIALS_JSON") else sa_path.name,
        webhook_configured=bool(cfg.get("GOOGLE_APPS_SCRIPT_WEBHOOK_URL")),
        regions=regions,
    )


@bp.post("/sheets/test")
def test_sheet_publish():
    """
    Verify Google Sheets connectivity immediately by publishing the most recent
    completed `CollectionRun` (or a single synthetic diagnostic row if no run
    exists yet) using the saved `SheetTarget`.
    """
    target = sheet_target()
    cfg = current_app.config

    if target.all_columns:
        cols = ColumnConfig.query.order_by(ColumnConfig.position, ColumnConfig.id).all()
    else:
        cols = visible_columns()
    col_pairs = [(c.key, c.label) for c in cols]

    latest_run = (
        CollectionRun.query.filter(CollectionRun.interface_count > 0)
        .order_by(CollectionRun.id.desc())
        .first()
    )
    if latest_run:
        rows: List[Dict] = [s.to_row() for s in latest_run.snapshots]
    else:
        rows = [
            {
                "timestamp": "TEST",
                "device": "test-device",
                "hostname": "test-device",
                "region": "TEST",
                "interface": "et-0/0/0",
                "description": "Admin Panel Connectivity Check",
                "status_flag": "OK",
            }
        ]

    try:
        msg = publish_rows(
            rows,
            columns=col_pairs,
            publisher=target.publisher,
            spreadsheet_id=target.spreadsheet_id,
            worksheet_name=target.worksheet_name,
            credentials_file=cfg.get("GSHEET_CREDENTIALS_FILE", ""),
            credentials_json=cfg.get("GSHEET_CREDENTIALS_JSON", ""),
            webhook_url=cfg.get("GOOGLE_APPS_SCRIPT_WEBHOOK_URL", ""),
            webhook_token=cfg.get("GOOGLE_APPS_SCRIPT_WEBHOOK_TOKEN", ""),
        )
        target.last_status = msg
        audit(current_user, "admin.sheet_test_ok", msg)
        db.session.commit()
        flash(f"Google Sheets test succeeded: {msg}", "success")
    except PublishError as exc:
        target.last_status = f"ERROR: {exc}"
        audit(current_user, "admin.sheet_test_failed", str(exc))
        db.session.commit()
        flash(f"Google Sheets test failed: {exc}", "danger")

    return redirect(url_for("admin.sheets"))


@bp.post("/regions/add")
def add_region():
    """Upsert a hostname site-code -> Region mapping (`klpr` -> `Kathmandu`)."""
    code = (request.form.get("site_code") or "").strip().lower()
    name = (request.form.get("region_name") or "").strip()
    if not code or not name:
        flash("Both Site Code and Region Name are required.", "danger")
        return redirect(url_for("admin.sheets"))

    mapping = RegionMapping.query.filter_by(site_code=code).first()
    if mapping is None:
        mapping = RegionMapping(site_code=code[:32], region_name=name[:64])
        db.session.add(mapping)
    else:
        mapping.region_name = name[:64]

    audit(current_user, "admin.region_saved", f"{code} -> {name}")
    db.session.commit()
    flash(f"Region mapping '{code}' -> '{name}' saved.", "success")
    return redirect(url_for("admin.sheets"))


@bp.post("/regions/<int:region_id>/delete")
def delete_region(region_id: int):
    """Remove a custom site-code -> Region mapping."""
    mapping = db.session.get(RegionMapping, region_id)
    if mapping:
        audit(current_user, "admin.region_deleted", mapping.site_code)
        db.session.delete(mapping)
        db.session.commit()
        flash("Region mapping removed.", "info")
    return redirect(url_for("admin.sheets"))


# ---------------------------------------------------------------------------
# 5. Portal User Management & Audit Log
# ---------------------------------------------------------------------------
@bp.route("/users", methods=["GET", "POST"])
def users():
    """
    Create portal accounts (operators or admins) and inspect the recent
    `AuditLog` trail.
    """
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        jump_user = (request.form.get("jumphost_username") or "").strip() or None
        is_admin = request.form.get("is_admin") == "on"

        if len(username) < 2 or len(password) < 10:
            flash("Username (min 2 chars) and password (min 10 chars) are required.", "danger")
            return redirect(url_for("admin.users"))
        if User.query.filter_by(username=username).first():
            flash(f"User '{username}' already exists.", "danger")
            return redirect(url_for("admin.users"))

        new_user = User(
            username=username[:80],
            jumphost_username=jump_user,
            is_admin=is_admin,
            active=True,
        )
        new_user.set_password(password)
        db.session.add(new_user)
        audit(current_user, "admin.user_created", f"username={username} is_admin={is_admin}")
        db.session.commit()
        flash(f"User '{username}' created.", "success")
        return redirect(url_for("admin.users"))

    all_users = User.query.order_by(User.username).all()
    audits = AuditLog.query.order_by(AuditLog.id.desc()).limit(100).all()
    return render_template(
        "admin/users.html",
        active_tab="users",
        users=all_users,
        audits=audits,
    )


@bp.post("/users/<int:user_id>/toggle")
def toggle_user(user_id: int):
    """
    Enable/disable a user or promote/demote admin privileges.

    Prevents an administrator from locking out or demoting their own currently
    active session so the system can never be left with zero admins.
    """
    target_user = db.session.get(User, user_id)
    if target_user is None:
        abort(404)
    if target_user.id == current_user.id:
        flash("You cannot deactivate or demote your own active admin account.", "warning")
        return redirect(url_for("admin.users"))

    field = request.form.get("field")
    if field == "active":
        target_user.active = not target_user.active
    elif field == "is_admin":
        target_user.is_admin = not target_user.is_admin
    else:
        flash("Unknown user toggle action.", "danger")
        return redirect(url_for("admin.users"))

    audit(
        current_user,
        "admin.user_updated",
        f"username={target_user.username} active={target_user.active} is_admin={target_user.is_admin}",
    )
    db.session.commit()
    flash(f"Updated '{target_user.username}'.", "success")
    return redirect(url_for("admin.users"))
