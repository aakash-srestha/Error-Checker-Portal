# Juniper Interface Error & CRC Web Portal

Flask 3 web portal and separate Admin Panel for extracting, normalizing, storing, and publishing physical interface error counters from Juniper routers over SSH through a swappable user jumphost layer.

## Architecture Overview

1. **Swappable Jumphost Access Layer (`collector/jumphost_provider.py`)**
   - Defines the abstract `JumphostProvider`, `DeviceSession`, and `Credentials` contracts.
   - `collector/providers/ssh_jumphost.py` tunnels SSH (`direct-tcpip`) through `<user>@jumphost.wlink.com.np -p 3128` to the target Juniper router on port 22.
   - `collector/providers/oauth_jumphost.py` is the drop-in placeholder for the future OAuth broker (`JUMPHOST_PROVIDER=oauth`). Nothing outside `collector/providers/` imports `paramiko`.
   - Passwords are never stored on disk, in `.env`, or in logs. They come from the request form, an SSH private key, or a local SSH agent, and are wiped from memory immediately when the SSH session closes.

2. **Juniper JSON Extraction & Normalization (`collector/juniper_client.py`, `parser.py`, `normalizer.py`)**
   - Runs `show version | display json` (hostname), `show interfaces descriptions | display json` (physical/logical inventory and `[aeNN]` bundle membership), and `show interfaces <name> extensive | display json` across physical interfaces.
   - Extracts all 5 statistics groups (`input-error-list`, `output-error-list`, `stp-traffic-statistics`, `ethernet-fec-statistics`, `ethernet-mac-statistics`), distinguishes unsupported counters (`None` / `n/a`) from `0`, builds `Raw Error Match Output`, resolves `Region`, and evaluates `Status Flag` (`OK`, `WARN`, `ALERT`, `DOWN`, `ERROR`).

3. **Persistence & Google Sheets (`app/models.py`, `publishers/gsheets.py`)**
   - Stores every run in SQLAlchemy (`Device`, `CollectionRun`, `InterfaceSnapshot`, `AuditLog`) and appends rows to Google Sheets via either `gspread` (`service_account.json`) or the Apps Script webhook (`google_apps_script_bridge.gs`).

4. **Portal & Separate Admin Panel (`app/portal/`, `app/admin/`)**
   - **Portal (`/`, `/runs`):** query a Juniper router (or test offline with **Demo / Sample mode**), filter by Status Flag or search text, and download CSV exports.
   - **Admin Panel (`/admin/*`):** blueprint-wide admin-only guard (`403` for non-admin users); configure visible columns/field groups, column order, and display labels; edit Status Flag thresholds (with optional live re-evaluation of stored snapshots); manage Google Sheet ID/URL and worksheet tab name; manage hostname site-code to Region mappings; and manage portal accounts and audit logs.

---

## Project Structure

```text
Python CRC page/
├── .env.example
├── requirements.txt
├── config.py
├── run.py
├── google_apps_script_bridge.gs
├── app/
│   ├── __init__.py
│   ├── extensions.py
│   ├── models.py
│   ├── auth/          # Login, logout, account profile, @admin_required
│   ├── portal/        # Device query form, dynamic table, run history, CSV export
│   ├── admin/         # Separate admin-only panel (columns, thresholds, sheets, users)
│   ├── static/
│   └── templates/
├── collector/
│   ├── jumphost_provider.py
│   ├── juniper_client.py
│   ├── parser.py
│   ├── normalizer.py
│   ├── service.py
│   └── providers/
│       ├── ssh_jumphost.py
│       ├── oauth_jumphost.py
│       └── sample_jumphost.py
├── publishers/
│   └── gsheets.py
├── samples/
└── tests/
```

---

## Quick Start

### 1. Create Virtual Environment and Install Dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure Environment and Create First Admin Account

```powershell
Copy-Item .env.example .env
flask --app run create-admin admin
```

You will be prompted for an administrator portal password (minimum 10 characters; stored only as a salted password hash).

### 3. Start the Web Portal

Development:
```powershell
python run.py
```
Open `http://127.0.0.1:5000` in your browser and sign in. Tick **Demo / Sample mode** on the Device Query form to test the entire pipeline offline before querying a live Juniper router.

Production (Windows with Waitress / Linux with Gunicorn behind HTTPS):
```powershell
pip install waitress
waitress-serve --listen=0.0.0.0:8000 run:app
```

### 4. Run Automated Tests

```powershell
pytest -q
```

---

## Google Sheets Setup

Choose either method in **Admin Panel -> Google Sheets & Regions** (`/admin/sheets`):

1. **Service Account (`gspread`):** place `service_account.json` in the project root (or set `GSHEET_CREDENTIALS_JSON` to the raw JSON string on cloud hosts like Render), share the target Google Sheet with the service account's `client_email` (Editor permission), and paste the Spreadsheet ID or full Google Sheet URL into the Admin Panel.
2. **Apps Script Webhook (`webhook`):** deploy `google_apps_script_bridge.gs` inside your Google Sheet (`Extensions -> Apps Script -> Deploy -> Web app`), set `GOOGLE_APPS_SCRIPT_WEBHOOK_URL` in `.env`, and select `webhook` in the Admin Panel.

---

## Deploying to Render

This repository includes a declarative [render.yaml](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/render.yaml) Blueprint that provisions both the Flask/Gunicorn Web Service and a Render PostgreSQL database:

1. Ensure `jumphost.wlink.com.np:3128` is reachable from Render's outbound network.
2. In the [Render Dashboard](https://dashboard.render.com/), click **New -> Blueprint** and connect `aakash-srestha/Error-Checker-Portal`.
3. When prompted for `sync: false` secrets, enter:
   - `ADMIN_BOOTSTRAP_PASSWORD` (minimum 10 characters; creates the initial `admin` portal login on first boot—rotate it under `/auth/account` and clear the variable afterwards).
   - `GSHEET_SPREADSHEET_NAME` and either `GSHEET_CREDENTIALS_JSON` (Service Account JSON string) or `GOOGLE_APPS_SCRIPT_WEBHOOK_URL`.
4. Render automatically wires `DATABASE_URL` from `error-checker-db` (normalized to `postgresql+psycopg://`), sets `FLASK_ENV=production`, enables HTTPS cookies and `ProxyFix`, and monitors `/healthz`.
