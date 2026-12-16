"""
app/portal/routes.py
====================

Operator-facing portal views:
* `GET/POST /`               - Device query form + normalized results table
                               governed dynamically by `ColumnConfig`.
* `GET /runs`                - Historical `CollectionRun` audit list.
* `GET /runs/<run_id>/csv`   - Download a run's rows as CSV using the active
                               Admin Panel column order and labels.
"""

from __future__ import annotations

import csv
import io
import os
from typing import Dict, List, Optional

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from app.extensions import db
from app.models import CollectionRun, visible_columns
from app.portal.forms import DeviceQueryForm
from collector.delta import compute_run_deltas
from collector.jumphost_provider import Credentials, JumphostError
from collector.normalizer import project_row
from collector.providers.sample_jumphost import SampleJumphostProvider
from collector.service import InvalidDeviceName, run_collection

bp = Blueprint("portal", __name__)


def _parse_interface_filter(raw: Optional[str]) -> Optional[List[str]]:
    """
    Split an optional comma-separated interface string ("ae21, et-0/0/0")
    into a clean list, or return None when empty.
    """
    if not raw or not raw.strip():
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


def _summarize_statuses(rows: List[Dict]) -> Dict[str, int]:
    """
    Count rows per Status Flag (`OK`, `WARN`, `ALERT`, `DOWN`, `ERROR`) so the
    portal header can show an immediate health breakdown for the device.
    """
    counts = {"TOTAL": len(rows), "OK": 0, "WARN": 0, "ALERT": 0, "DOWN": 0, "ERROR": 0}
    for r in rows:
        flag = r.get("status_flag", "OK")
        counts[flag] = counts.get(flag, 0) + 1
    return counts


@bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    """
    Main portal screen:
      * On GET: pre-fills `jumphost_username` from the logged-in user's profile
        (or `JUMPHOST_USER` env fallback) and displays either `?run_id=<id>` or
        the most recent completed `CollectionRun`.
      * On POST: builds ephemeral `Credentials`, calls `run_collection()`,
        flashes the outcome + Google Sheets status, and redirects to
        `/?run_id=<new_id>` (Post/Redirect/Get pattern prevents duplicate SSH
        runs on browser refresh).
    """
    form = DeviceQueryForm()

    if request.method == "GET":
        form.jumphost_username.data = (
            current_user.jumphost_username
            or os.getenv("JUMPHOST_USER", "")
            or current_user.username
        )

    if form.validate_on_submit():
        jump_creds = Credentials(
            username=form.jumphost_username.data.strip(),
            password=form.jumphost_password.data or None,
        )
        dev_creds = None
        if (form.device_username.data and form.device_username.data.strip()) or form.device_password.data:
            dev_creds = Credentials(
                username=(form.device_username.data or "").strip()
                or jump_creds.username,
                password=form.device_password.data or jump_creds.password,
            )

        provider = SampleJumphostProvider() if form.demo_mode.data else None

        try:
            run = run_collection(
                device_name=form.device_name.data,
                jumphost_creds=jump_creds,
                device_creds=dev_creds,
                user=current_user,
                bulk=bool(form.bulk_mode.data),
                only_interfaces=_parse_interface_filter(form.only_interfaces.data),
                provider=provider,
            )
            flash(
                f"Collected {run.interface_count} interface(s) from {run.device.name} "
                f"[{run.status}]. Google Sheets: {run.sheet_status}",
                "success" if run.status == "SUCCESS" else "warning",
            )
            return redirect(url_for("portal.index", run_id=run.id))
        except InvalidDeviceName as exc:
            jump_creds.wipe()
            if dev_creds:
                dev_creds.wipe()
            flash(str(exc), "danger")
        except JumphostError as exc:
            flash(f"Collection failed: {exc}", "danger")

    # Select which CollectionRun to display below the query card.
    run_id = request.args.get("run_id", type=int)
    if run_id:
        active_run = db.session.get(CollectionRun, run_id)
        if active_run is None:
            abort(404)
    else:
        active_run = (
            CollectionRun.query.filter(CollectionRun.status.in_(["SUCCESS", "PARTIAL"]))
            .order_by(CollectionRun.id.desc())
            .first()
        )

    columns = visible_columns()
    all_rows = [snap.to_row() for snap in active_run.snapshots] if active_run else []
    summary = _summarize_statuses(all_rows)

    # Optional table filtering (status filter & text substring search).
    status_filter = (request.args.get("status") or "ALL").upper()
    search_q = (request.args.get("q") or "").strip().lower()

    filtered_rows = all_rows
    if status_filter == "FLAGGED":
        filtered_rows = [r for r in filtered_rows if r.get("status_flag") != "OK"]
    elif status_filter in {"OK", "WARN", "ALERT", "DOWN", "ERROR"}:
        filtered_rows = [r for r in filtered_rows if r.get("status_flag") == status_filter]

    if search_q:
        filtered_rows = [
            r
            for r in filtered_rows
            if search_q in (r.get("interface") or "").lower()
            or search_q in (r.get("bundle") or "").lower()
            or search_q in (r.get("description") or "").lower()
            or search_q in (r.get("raw_error_match") or "").lower()
        ]

    previous_run = None
    if active_run:
        previous_run = (
            CollectionRun.query.filter(
                CollectionRun.device_id == active_run.device_id,
                CollectionRun.id < active_run.id,
                CollectionRun.status.in_(["SUCCESS", "PARTIAL"]),
            )
            .order_by(CollectionRun.id.desc())
            .first()
        )

    return render_template(
        "portal/index.html",
        form=form,
        active_run=active_run,
        previous_run=previous_run,
        columns=columns,
        rows=filtered_rows,
        summary=summary,
        status_filter=status_filter,
        search_q=request.args.get("q", ""),
    )


@bp.get("/runs")
@login_required
def runs():
    """
    Display the 100 most recent device collection runs across all operators.
    """
    recent_runs = (
        CollectionRun.query.order_by(CollectionRun.id.desc()).limit(100).all()
    )
    return render_template("portal/runs.html", runs=recent_runs)


@bp.get("/runs/<int:run_id>/csv")
@login_required
def export_csv(run_id: int) -> Response:
    """
    Stream a `CollectionRun` as a downloadable CSV file whose headers and column
    order match the Admin Panel's currently visible columns.
    """
    run = db.session.get(CollectionRun, run_id)
    if run is None:
        abort(404)

    cols = visible_columns()
    keys = [c.key for c in cols]
    headers = [c.label for c in cols]

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for snap in run.snapshots:
        writer.writerow(project_row(snap.to_row(), keys))

    filename = f"{run.device.name}_run_{run.id}.csv"
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@bp.get("/compare")
@login_required
def compare():
    """
    Compare two `CollectionRun` snapshots of the same Juniper device to isolate
    interfaces whose error counters are actively growing (`GROWING`) versus
    static historical totals (`STABLE`).

    Query parameters:
      * `target_id`: Newer run ID (defaults to latest completed run).
      * `base_id`:   Older baseline run ID for the same device (defaults to the
                     immediately preceding completed run for that device).
      * `only_growing`: If `"1"`, hide `STABLE` interfaces.
    """
    target_id = request.args.get("target_id", type=int)
    if target_id:
        target_run = db.session.get(CollectionRun, target_id)
        if target_run is None:
            abort(404)
    else:
        target_run = (
            CollectionRun.query.filter(CollectionRun.status.in_(["SUCCESS", "PARTIAL"]))
            .order_by(CollectionRun.id.desc())
            .first()
        )

    device_runs: List[CollectionRun] = []
    base_run: Optional[CollectionRun] = None
    diffs: List[Dict] = []
    counts = {"GROWING": 0, "RESET": 0, "NEW": 0, "STABLE": 0}

    if target_run:
        device_runs = (
            CollectionRun.query.filter(
                CollectionRun.device_id == target_run.device_id,
                CollectionRun.status.in_(["SUCCESS", "PARTIAL"]),
            )
            .order_by(CollectionRun.id.desc())
            .limit(50)
            .all()
        )
        base_id = request.args.get("base_id", type=int)
        if base_id:
            candidate = db.session.get(CollectionRun, base_id)
            if candidate and candidate.device_id == target_run.device_id:
                base_run = candidate
        else:
            base_run = next((r for r in device_runs if r.id < target_run.id), None)

        if base_run:
            # Restrict delta checks to currently visible counter columns so
            # hidden field groups stay respected unless all counters are shown.
            vis_counter_keys = [c.key for c in visible_columns() if "." in c.key]
            diffs = compute_run_deltas(
                base_rows=[s.to_row() for s in base_run.snapshots],
                target_rows=[s.to_row() for s in target_run.snapshots],
                keys=vis_counter_keys or None,
            )
            for item in diffs:
                st = item["delta_state"]
                counts[st] = counts.get(st, 0) + 1

    only_growing = request.args.get("only_growing") == "1"
    if only_growing:
        diffs = [d for d in diffs if d["delta_state"] != "STABLE"]

    return render_template(
        "portal/compare.html",
        target_run=target_run,
        base_run=base_run,
        device_runs=device_runs,
        diffs=diffs,
        counts=counts,
        only_growing=only_growing,
    )

