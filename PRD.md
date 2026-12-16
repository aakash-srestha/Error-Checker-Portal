# Product Requirements Document (PRD): Juniper Interface Error & CRC Web Portal

## 1. Project Overview

The **Juniper Interface Error & CRC Web Portal** is a Python/Flask web application with a separate role-restricted **Admin Panel** designed for Network Operations Center (NOC) and ISP core/BNG engineers. Its primary goal is to connect to Juniper routers (such as Junos MX960 chassis) over SSH through a user-authenticated bastion jumphost, extract physical interface descriptions and extensive error/CRC/FEC/MAC/STP statistics in JSON format, normalize and evaluate link health against configurable thresholds, store historical snapshots in a relational database, compare counter deltas across runs, and publish formatted audit rows to Google Sheets.

The system isolates device transport behind an abstract jumphost interface ([collector/jumphost_provider.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/jumphost_provider.py)) so the current Paramiko SSH tunnel implementation can be replaced later by an OAuth-based access broker without modifying collection, parsing, database, or UI modules.

### Technology Stack (Inferred from [requirements.txt](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/requirements.txt) and [config.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/config.py))
- **Backend Framework:** Python 3.12+, Flask 3.x (`Flask>=3.0.0`)
- **ORM & Database:** Flask-SQLAlchemy (`Flask-SQLAlchemy>=3.1.1`, `SQLAlchemy>=2.0.25`); SQLite by default (`instance/portal.db`), configurable via `DATABASE_URL` for PostgreSQL
- **Authentication & Security:** Flask-Login (`Flask-Login>=0.6.3`), Flask-WTF (`Flask-WTF>=1.2.1`) for global CSRF protection and form validation, Werkzeug password hashing
- **SSH Transport:** Paramiko (`paramiko>=3.4.0`)
- **Google Sheets Publishing:** `gspread>=6.1.0` + `google-auth>=2.29.0` (Service Account mode) or stdlib `urllib.request` + Google Apps Script Web App ([google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs))
- **Testing:** Pytest (`pytest>=8.0.0`)

---

## 2. Feature List

- **Swappable Jumphost Access Layer ([collector/jumphost_provider.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/jumphost_provider.py)):** Defines abstract `JumphostProvider`, `DeviceSession`, and memory-safe `Credentials` contracts decoupling router communication from underlying SSH or OAuth transports.
- **Persistent-Shell SSH Jumphost Provider ([collector/providers/ssh_jumphost.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/providers/ssh_jumphost.py)):** Tunnels SSH (`direct-tcpip`) through a bastion host to Juniper routers and executes all CLI commands over a single persistent interactive `mgd` shell per collection run.
- **Offline Sample Provider / Demo Mode ([collector/providers/sample_jumphost.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/providers/sample_jumphost.py)):** Simulates a Juniper router using local JSON captures in `samples/` so operators and tests can exercise the full pipeline without live SSH connectivity.
- **OAuth Jumphost Provider Stub ([collector/providers/oauth_jumphost.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/providers/oauth_jumphost.py)):** Provides a registered factory placeholder (`JUMPHOST_PROVIDER=oauth`) for future migration to an OAuth device-access service.
- **Juniper CLI Collector ([collector/juniper_client.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/juniper_client.py)):** Orchestrates Junos operational JSON commands (`show version`, `show interfaces descriptions`, and per-interface or bulk `show interfaces extensive`) with interface prefix and allowlist filtering.
- **Junos JSON Parser ([collector/parser.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/parser.py)):** Strips CLI prompts/banners, merges duplicate Junos JSON list keys, unwraps Junos `[{"data": ...}]` leaf nodes, extracts AE bundle tags, and parses 33 error counters across 5 statistics groups.
- **Data Normalizer & Status Flag Engine ([collector/normalizer.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/normalizer.py)):** Flattens device records into a 42-column schema, maps hostnames to geographic regions, evaluates worst-case health flags (`OK`, `WARN`, `ALERT`, `DOWN`, `ERROR`), and sanitizes cells against spreadsheet formula injection.
- **Snapshot Counter-Delta Engine ([collector/delta.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/delta.py)):** Compares two historical runs of the same device to classify interfaces as `GROWING`, `RESET`, `NEW`, or `STABLE` based on counter changes over elapsed seconds.
- **Collection Orchestration Service ([collector/service.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/service.py)):** Validates target hostnames, manages database `CollectionRun` lifecycle and audit logging, wipes ephemeral credentials immediately after SSH exit, saves snapshots, and triggers Google Sheets export.
- **Dual-Mode Google Sheets Publisher ([publishers/gsheets.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/publishers/gsheets.py) & [google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs)):** Appends and styles normalized rows in Google Sheets via either a Google Service Account (`gspread`) or an HTTPS Google Apps Script webhook.
- **Authentication & Self-Service Profile ([app/auth/routes.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/auth/routes.py)):** Provides session login/logout with IP brute-force rate limiting, open-redirect protection, password rotation, default jumphost username storage, and `@admin_required` authorization.
- **Operator Web Portal ([app/portal/routes.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/portal/routes.py)):** Delivers the device extraction form, status-filtered dynamic results table, run history browser, CSV downloader, and run-to-run counter-delta comparison UI.
- **Separate Admin Panel ([app/admin/routes.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/admin/routes.py)):** Restricts `/admin/*` to administrators to manage column/group visibility, column order and labels, Status Flag thresholds (with optional historical recomputation), Google Sheets targets, region mappings, portal users, and audit logs.
- **Application Factory, Seeder & CLI ([app/__init__.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/__init__.py)):** Initializes extensions, security headers, idempotent database defaults, `/healthz` liveness endpoint, and `flask create-admin` / `flask seed` CLI commands.

---

## 3. Functional Requirements

> **Note on Incomplete Features in Current Codebase:**
> 1. **OAuth Jumphost Transport:** [collector/providers/oauth_jumphost.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/providers/oauth_jumphost.py) is a stub raising `NotImplementedError`; full OAuth token exchange requirements are not yet specified in code.
> 2. **Live Progress Streaming:** `JuniperClient.__init__` accepts an optional `progress(done, total, ifname)` callback, but no caller in `service.py` or `portal/routes.py` currently wires it to the UI.
> 3. **Automated Email Alerts & Summary Tab:** `.env.example` defines `SMTP_*` and `GSHEET_SUMMARY_WORKSHEET`, and [google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs) contains an email-sending branch when `payload.alert_html_body` and `payload.alert_count` are supplied, but the Python publisher does not currently generate alert email payloads or write to a summary tab.

### 3.1 Authentication, Authorization & Account Management
1. **Portal Login (`GET/POST /auth/login`):**
   - Users must authenticate with a portal `username` (2–80 chars) and `password` before accessing any `/` or `/admin/*` route.
   - Passwords must be verified in constant time against salted Werkzeug hashes (`User.check_password`). Disabled accounts (`User.active == False`) must fail identically to invalid passwords with the generic message `"Invalid username or password."`
   - **Rate Limiting:** Track failed attempts per client IP across a 60-second sliding window. After 5 failures within 60 seconds, return HTTP `429` with `"Too many failed login attempts. Please wait 60 seconds."` and log `auth.rate_limited` in `AuditLog`. Clear the IP's failure list upon successful login.
   - **Post-Login Redirect Validation:** Honor `?next=<path>` only if it starts with `/`, does not start with `//`, contains no backslash `\`, and parses with empty `scheme` and `netloc`; otherwise redirect to `portal.index` (`/`).
2. **Portal Logout (`POST /auth/logout`):**
   - Must require `POST` with a valid CSRF token, write `auth.logout` to `AuditLog`, terminate the Flask-Login session, and redirect to `/auth/login`.
3. **Account Self-Service (`GET/POST /auth/account`):**
   - Authenticated users can save a non-secret default `jumphost_username` (up to 80 chars) used to pre-populate the Device Query form.
   - Users can rotate their portal password (minimum 10 characters, confirmed via matching repeat field) only after supplying their valid `current_password`.
4. **Admin-Only Access Control:**
   - Every endpoint under `/admin/*` must execute a blueprint-wide `@bp.before_request` guard (`_enforce_admin`).
   - Unauthenticated users redirect to `/auth/login?next=<full_path>`.
   - Authenticated users with `is_admin == False` must trigger an `admin.denied` `AuditLog` commit and receive HTTP `403 Forbidden`.

### 3.2 Jumphost & Juniper SSH Data Extraction
1. **Ephemeral Credential Lifecycle:**
   - SSH passwords must never be stored in `.env`, `config.py`, database tables, or logs.
   - Credentials enter per request via `DeviceQueryForm` (password), configured `JUMPHOST_KEY_FILE` (private key), or local SSH agent (`use_agent=True`).
   - `Credentials.__repr__` must mask `password` as `'***'` when set.
   - `collector/service.py` must call `.wipe()` on both `jumphost_creds` and `device_creds` inside a `finally` block immediately when `open_device_session()` exits.
2. **Two-Hop SSH Tunnelling (`SSHJumphostProvider`):**
   - Connect to `JUMPHOST_ADDR:JUMPHOST_PORT` (default `jumphost.wlink.com.np:3128`).
   - If `SSH_KNOWN_HOSTS` is set, load host keys and enforce `paramiko.RejectPolicy()`; otherwise load system host keys with `WarningPolicy()`.
   - Enable 30-second transport keepalives on the jumphost connection and open a `direct-tcpip` channel from `127.0.0.1:0` to `<device>:JUNIPER_PORT` (default `22`).
   - Authenticate a second `paramiko.SSHClient` over that channel using `device_creds` (or reuse `jumphost_creds` when `device_creds` is omitted).
   - If any hop fails, close any already-opened client(s) and raise domain exceptions (`JumphostAuthError`, `JumphostConnectionError`).
3. **Single Persistent CLI Shell (`SSHDeviceSession`):**
   - Lazily open one interactive shell (`invoke_shell(term="dumb", width=512, height=1000)`) per device session so the router records only one `UI_LOGIN_EVENT` and one `UI_LOGOUT_EVENT` across all interface queries.
   - Wait for the Junos prompt (`/(?:^|\n)[^\r\n]*@[^\r\n]+[>#]\s*$/`), then execute `set cli screen-length 0` and `set cli screen-width 0` once.
   - For each `run(command, timeout)`: drain unread bytes, send `command + "\n"`, read chunks until the Junos prompt regex matches or timeout expires, and raise `DeviceCommandError` if timeout occurs or the output body starts with `"error:"`.
   - On `close()`: send `exit\n` to the shell, close the shell channel, close the device SSH client, and close the jumphost SSH client.
4. **Device & Interface Name Validation:**
   - Validate `device_name` against `^[A-Za-z0-9][A-Za-z0-9._\-]{0,126}$` before creating database records or opening SSH connections; raise `InvalidDeviceName` on mismatch.
   - Validate every interface `name` against `^[A-Za-z0-9][A-Za-z0-9/:.\-]{0,63}$` before interpolating into `show interfaces {name} extensive | display json`.
5. **Junos Command Hierarchy (`JuniperClient.collect`):**
   - **Step A (Hostname):** Run `show version | display json` (best-effort; log warning and return `None` on failure without aborting). Support single-RE (`software-information`), dual-RE (`multi-routing-engine-results`), and CLI prompt fallback (`user@host_MODEL>`).
   - **Step B (Inventory & Descriptions):** Run `show interfaces descriptions | display json` to obtain physical and logical interfaces.
   - **Step C (Target Selection):**
     - Keep physical interfaces (`is_logical == False`) whose names start with `DEFAULT_PREFIXES = ("ge-", "xe-", "et-", "ae")`.
     - If `only_interfaces` is provided: ignore tokens matching `"all"`, `"*"`, or `"any"` (case-insensitive, treated as no filter). Otherwise filter targets to the requested names, and append any explicitly requested valid interface name missing from `descriptions` (such as an `ae` bundle without a description) so it is still queried directly.
   - **Step D (Error Counters):**
     - Default (`bulk=False`): run `show interfaces <name> extensive | display json` per target interface.
     - Bulk (`bulk=True`): run `show interfaces extensive | display json` once and index results by interface name.
     - Isolate per-interface `DeviceCommandError`, `ParseError`, or `ValueError` into `CollectedInterface.error` so one faulty port marks the run `PARTIAL` rather than aborting other ports.
   - **Zero-Interface Guard:** If 0 rows are collected after filtering, mark `CollectionRun.status = "FAILED"` with diagnostic counts (`descriptions physical=X logical=Y targets=Z sample=[...]`).

### 3.3 Junos JSON Parsing, Normalization & Status Evaluation
1. **Junos JSON Quirks (`collector/parser.py`):**
   - Locate the root JSON brace (preferring a standalone `{` line to skip echoed prompts or `{master}` banners) and decode exactly one JSON value via `JSONDecoder.raw_decode` so trailing `{master}` or prompt lines are ignored.
   - **Duplicate Key Merging:** Use an `object_pairs_hook` (`_merge_duplicate_keys`) that concatenates list values when Junos emits duplicate keys (e.g., multiple `"physical-interface"` or `"logical-interface"` arrays in the same `interface-information` object).
   - Unwrap Junos leaves (`node[key][0]["data"]`), converting numeric strings to `int` or `float`, `[null]` flag arrays to `True`, and missing counters to `None` (never `0`).
2. **Bundle (AE) Resolution:**
   - If the interface name matches `^ae\d+$` (case-insensitive), its bundle is its own lowercase name (e.g., `ae21`).
   - Otherwise search `description` for `\[(ae\d+)\]` (e.g., `jnpr-lmhi-01_et-0/1/2[ae8]` -> `ae8`). Return `None` (normalized to `""`) if absent.
3. **42-Column Canonical Schema:**
   - **7 Leading Meta Columns:** `timestamp` (UTC ISO-8601 seconds), `device`, `hostname`, `region`, `bundle`, `interface`, `description`.
   - **33 Counter Columns (`<group>.<field>`):**
     - `input-error-list` (10): `input-errors`, `input-drops`, `framing-errors`, `input-runts`, `input-discards`, `input-l3-incompletes`, `input-l2-channel-errors`, `input-l2-mismatch-timeouts`, `input-fifo-errors`, `input-resource-errors`.
     - `output-error-list` (9): `carrier-transitions`, `output-errors`, `output-collisions`, `output-drops`, `aged-packets`, `mtu-errors`, `hs-link-crc-errors`, `output-fifo-errors`, `output-resource-errors`.
     - `stp-traffic-statistics` (4): `stp-input-bytes-dropped`, `stp-output-bytes-dropped`, `stp-input-packets-dropped`, `stp-output-packets-dropped`.
     - `ethernet-fec-statistics` (4): `fec_ccw_count`, `fec_nccw_count`, `fec_ccw_error_rate`, `fec_nccw_error_rate`.
     - `ethernet-mac-statistics` (6): `input-crc-errors`, `output-crc-errors`, `input-fifo-errors`, `output-fifo-errors`, `input-total-errors`, `output-total-errors`.
   - **2 Trailing Meta Columns:** `status_flag`, `raw_error_match` (semicolon-separated `<group>.<field>=<val>` for all non-zero counters, or collection error text).
4. **Region Resolution (`detect_region`):**
   - Extract lowercase site code via `^[a-z]+-([a-z0-9]+)-\d+` (e.g., `jnpr-klpr-01_MX960` -> `klpr`).
   - Return admin-configured `RegionMapping` value if present, else uppercase site code (`KLPR`), else `"UNKNOWN"`.
5. **Status Flag Precedence & Threshold Evaluation (`evaluate_status`):**
   - Severity order (highest wins): `ERROR` > `DOWN` > `ALERT` > `WARN` > `OK`.
   - If `_collection_error` is set -> return `("ERROR", [error_msg])`.
   - If `_admin_status == "up"` and `_oper_status == "down"` -> initialize status to `"DOWN"` (`"admin up / oper down"`).
   - For each enabled `ThresholdRule`: skip if counter value is `None`; if `alert is not None and value >= alert` -> escalate to `ALERT`; else if `warn is not None and value >= warn` -> escalate to `WARN`. Collect all trigger strings (`"ALERT key=val >= threshold"`) in `_status_reasons`.

### 3.4 Snapshot Counter-Delta Comparison (`collector/delta.py`)
1. Match interfaces by `interface` name between an older baseline `CollectionRun` and a newer target `CollectionRun` of the same `device_id`.
2. Compute `elapsed_seconds = max(0.0, target_ts - base_ts)`.
3. Compare visible counter columns (skipping pairs where either value is `None`):
   - ** missing in baseline:** `delta_state = "NEW"`.
   - **`curr_val < prev_val` (counter cleared or FPC rebooted):** record reset; `diff = curr_val`. If `diff > 0`, mark growth (`"+diff (reset from prev)"`).
   - **`curr_val >= prev_val`:** `diff = curr_val - prev_val`. If `diff > 0`, mark growth (`"+diff (prev -> curr)"`).
   - Final `delta_state`: `"GROWING"` if any counter had `diff > 0`; else `"RESET"` if any counter decreased to `0`; else `"STABLE"`.
4. Sort output rows by priority: `GROWING` (0), `RESET` (1), `NEW` (2), `STABLE` (3), then alphabetically by `interface`.

### 3.5 Google Sheets Publication & Spreadsheet Formatting
1. **Resilience:** Database commit of `Device`, `CollectionRun`, and `InterfaceSnapshot` records is the system of record. Any Google Sheets failure (`PublishError`) must be caught, logged, and recorded in `CollectionRun.sheet_status` and `SheetTarget.last_status` without failing the portal run.
2. **Column Scope:**
   - When `SheetTarget.all_columns == True`, export all 42 columns in canonical `all_columns()` order so custom portal column reordering never alters the Google Sheet layout.
   - When `SheetTarget.all_columns == False`, export `visible_columns()` in admin-configured order and labels.
3. **Formula Injection Neutralization (`safe_cell`):**
   - Prefix any string value starting with `=`, `+`, `-`, `@`, `\t`, or `\r` with a leading apostrophe `'`. Convert `None` to `""`.
4. **Transports:**
   - **`gspread` mode:** Authenticate with `GSHEET_CREDENTIALS_FILE` (`service_account.json`), extract ID via `clean_spreadsheet_id()`, auto-create the worksheet tab if missing, sync Row 1 headers if empty or changed, apply frozen Row 1 + 6 columns and dark navy header formatting, and batch-append rows with `value_input_option="RAW"`.
   - **`webhook` mode:** HTTP `POST` JSON (`worksheet_name`, `headers`, `rows`, and optional `token`) to `GOOGLE_APPS_SCRIPT_WEBHOOK_URL`. In [google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs), verify `WEBHOOK_TOKEN` if set in Script Properties, sync Row 1 headers, freeze Row 1 + 6 columns, attach a filter, batch-write rows, apply zebra striping, `#,##0` numeric formatting, auto-resized columns (95–340 px), and Status Flag cell badge colors.

### 3.6 Admin Panel Management Workflows
1. **Columns & Field Groups (`/admin/columns`):**
   - Bulk update `visible`, integer `position`, and `label` (max 128 chars) for all 42 `ColumnConfig` records.
   - Quick-toggle visibility (`show` / `hide`) for an entire `group` (`meta` or any of the 5 Juniper statistics groups).
   - Reject and roll back any update that would leave `0` visible columns.
   - Provide one-click factory reset to `all_columns()` defaults (`position = idx * 10`, `visible = True`).
2. **Thresholds (`/admin/thresholds`):**
   - Bulk update `enabled`, `warn`, and `alert` floats for configured counters, plus add a new rule for any unconfigured counter key.
   - Reject negative numbers, non-numeric input, new rules with both `warn` and `alert` empty, or any rule where `warn > alert`.
   - When `recompute_existing` is ticked, immediately re-evaluate `status_flag` and `status_reasons` across all stored `InterfaceSnapshot` rows in the database.
   - Provide factory reset to the 14 `DEFAULT_THRESHOLDS`.
3. **Google Sheets & Regions (`/admin/sheets`):**
   - Update `spreadsheet_id` (accepting raw ID or full Google Sheets URL), `worksheet_name`, `publisher` (`gspread` | `webhook`), `enabled`, and `all_columns`.
   - Provide **Test Google Sheets Connection Now** (`POST /admin/sheets/test`), which publishes the latest non-empty `CollectionRun` (or a synthetic diagnostic row if no run exists).
   - Add/update (`POST /admin/regions/add`) and delete (`POST /admin/regions/<id>/delete`) `RegionMapping` entries.
4. **Users & Audit Log (`/admin/users`):**
   - Create portal users (username >= 2 chars, password >= 10 chars, optional default `jumphost_username`, optional `is_admin`).
   - Toggle `active` and `is_admin` on other accounts, blocking self-deactivation or self-demotion on `current_user.id`.
   - Display the 100 most recent `AuditLog` entries.

---

## 4. Data Structures

> **Note on Language Representation:**
> The codebase is implemented in **Python 3.12** using **SQLAlchemy ORM models** ([app/models.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/models.py)) and **`dataclasses`** (`collector/*.py`), plus JavaScript in [google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs). No TypeScript source files exist in the repository. Below, the exact database/Python structures are mapped to TypeScript `interface` and `type` definitions as requested so every property, nullability constraint, and relationship is explicit.

### 4.1 Database Models (SQLAlchemy Tables Represented as TypeScript Interfaces)

```typescript
export type RunStatus = "RUNNING" | "SUCCESS" | "PARTIAL" | "FAILED";
export type StatusFlag = "OK" | "WARN" | "ALERT" | "DOWN" | "ERROR";
export type SheetPublisherMode = "gspread" | "webhook";
export type FieldGroupName =
  | "meta"
  | "input-error-list"
  | "output-error-list"
  | "stp-traffic-statistics"
  | "ethernet-fec-statistics"
  | "ethernet-mac-statistics";

/** Table: users */
export interface User {
  id: number;                        // PK
  username: string;                  // unique, indexed, max 80 chars
  password_hash: string;             // salted werkzeug hash, max 255 chars
  is_admin: boolean;                 // default false; gates /admin/*
  active: boolean;                   // default true; maps to Flask-Login is_active
  jumphost_username: string | null;  // max 80 chars (non-secret UI default)
  created_at: string;                // ISO-8601 UTC datetime
  last_login: string | null;         // ISO-8601 UTC datetime
}

/** Table: devices */
export interface Device {
  id: number;                        // PK
  name: string;                      // unique, indexed, max 128 chars (queried host/IP)
  hostname: string | null;           // max 128 chars (from Junos show version / prompt)
  region: string | null;             // max 64 chars (resolved via detect_region)
  last_polled: string | null;        // ISO-8601 UTC datetime
  runs?: CollectionRun[];            // 1-to-many relationship
}

/** Table: collection_runs */
export interface CollectionRun {
  id: number;                        // PK
  device_id: number;                 // FK -> devices.id (indexed)
  user_id: number | null;            // FK -> users.id
  started_at: string;                // ISO-8601 UTC datetime (indexed)
  finished_at: string | null;        // ISO-8601 UTC datetime
  status: RunStatus;                 // default "RUNNING"
  message: string | null;            // error or diagnostic text
  interface_count: number;           // default 0
  sheet_status: string | null;       // max 255 chars; Google Sheets outcome
  device?: Device;
  user?: User | null;
  snapshots?: InterfaceSnapshot[];   // 1-to-many, cascade="all, delete-orphan"
}

/**
 * Table: interface_snapshots
 * Composite index: ix_snap_dev_if_ts (device_id, interface, timestamp)
 */
export interface InterfaceSnapshot {
  id: number;                                      // PK
  run_id: number;                                  // FK -> collection_runs.id (indexed)
  device_id: number;                               // FK -> devices.id
  timestamp: string;                               // ISO-8601 UTC datetime (indexed)
  hostname: string | null;                         // max 128 chars
  region: string | null;                           // indexed, max 64 chars
  bundle: string | null;                           // indexed, max 32 chars (e.g. "ae21")
  interface: string;                               // max 64 chars (e.g. "et-0/0/0")
  description: string | null;                      // max 255 chars
  admin_status: string | null;                     // max 16 chars ("up" | "down")
  oper_status: string | null;                      // max 16 chars ("up" | "down")
  status_flag: StatusFlag | null;                  // indexed, max 8 chars
  status_reasons: string[];                        // JSON array of trigger strings
  raw_error_match: string | null;                  // semicolon-joined non-zero counters
  counters: Record<string, number | null>;         // JSON map: "<group>.<field>" -> int|float|null
}

/** Table: column_config (seeded with 42 rows on first boot) */
export interface ColumnConfig {
  id: number;                        // PK
  key: string;                       // unique, max 128 chars (e.g. "bundle" or "input-error-list.input-errors")
  label: string;                     // max 128 chars (display header)
  group: FieldGroupName;             // max 64 chars, default "meta"
  position: number;                  // sort order ascending
  visible: boolean;                  // default true
}

/** Table: threshold_settings (seeded with 14 default rules on first boot) */
export interface ThresholdSetting {
  id: number;                        // PK
  key: string;                       // unique counter key, max 128 chars
  warn: number | null;               // inclusive float lower bound
  alert: number | null;              // inclusive float lower bound (>= warn)
  enabled: boolean;                  // default true
}

/** Table: region_mappings */
export interface RegionMapping {
  id: number;                        // PK
  site_code: string;                 // unique lowercase code, max 32 chars (e.g. "klpr")
  region_name: string;               // human-readable region, max 64 chars
}

/** Table: sheet_target (singleton row with id = 1) */
export interface SheetTarget {
  id: 1;
  spreadsheet_id: string;            // max 128 chars (cleaned Google Sheet ID)
  worksheet_name: string;            // max 100 chars, default "BNG_Error_Log"
  publisher: SheetPublisherMode;     // default "gspread" (or "webhook" if URL set at seed)
  enabled: boolean;                  // default true
  all_columns: boolean;              // true = canonical 42 cols; false = visible_columns()
  last_status: string | null;        // max 255 chars
  updated_at: string;                // ISO-8601 UTC datetime
}

/** Table: audit_log */
export interface AuditLog {
  id: number;                        // PK
  user_id: number | null;            // FK -> users.id (null for anonymous failed logins)
  action: string;                    // max 64 chars (e.g. "collect.start", "admin.denied")
  detail: string | null;             // non-secret context string
  created_at: string;                // ISO-8601 UTC datetime (indexed)
}
```

### 4.2 Collector In-Memory Data Structures & Webhook Payloads

```typescript
/** collector/jumphost_provider.py :: Credentials (never persisted) */
export interface Credentials {
  username: string;
  password?: string | null;          // excluded from repr; cleared by wipe()
  key_file?: string | null;
  key_passphrase?: string | null;    // excluded from repr; cleared by wipe()
  use_agent: boolean;                // default true
}

/** collector/parser.py :: InterfaceDescription */
export interface InterfaceDescription {
  name: string;
  admin_status: string | null;
  oper_status: string | null;
  description: string;
  bundle: string | null;
  is_logical: boolean;
}

/** collector/parser.py :: InterfaceErrors */
export interface InterfaceErrors {
  name: string;
  description: string | null;
  admin_status: string | null;
  oper_status: string | null;
  groups: Record<Exclude<FieldGroupName, "meta">, Record<string, number | null>>;
  raw_error_match: string;
}

/** collector/juniper_client.py :: CollectedInterface & DeviceCollection */
export interface CollectedInterface {
  name: string;
  description: string;
  bundle: string | null;
  admin_status: string | null;
  oper_status: string | null;
  errors: InterfaceErrors | null;
  error: string | null;
}

export interface DeviceCollection {
  device: string;
  hostname: string | null;
  interfaces: CollectedInterface[];
  logical: InterfaceDescription[];
  notes: string;
}

/** collector/delta.py :: compare_interface_rows() output */
export type DeltaState = "GROWING" | "RESET" | "NEW" | "STABLE";

export interface InterfaceDeltaResult {
  interface: string;
  bundle: string;
  description: string;
  status_flag: StatusFlag;
  delta_state: DeltaState;
  elapsed_seconds: number | null;
  deltas: Record<string, number>;
  growing_summary: string;
}

/** google_apps_script_bridge.gs :: Webhook POST Payload & Response */
export interface AppsScriptWebhookRequest {
  worksheet_name: string;
  headers: string[];
  rows: Array<Array<string | number>>;
  token?: string;                    // verified against Script Property WEBHOOK_TOKEN
  alert_count?: number;              // supported by bridge.gs; not currently sent by Python
  alert_subject?: string;
  alert_plain_body?: string;
  alert_html_body?: string;
}

export interface AppsScriptWebhookResponse {
  status: "ok" | "error";
  appended_rows?: number;
  email_sent?: boolean;
  message?: string;
}
```

---

## 5. API Interfaces

> **Note on HTTP & Stub Interfaces:**
> 1. Except for `GET /healthz` (`application/json`) and `GET /runs/<run_id>/csv` (`text/csv`), all Flask routes accept `application/x-www-form-urlencoded` form submissions (with `csrf_token`) and return server-rendered HTML (`text/html`) or `302` redirects. No standalone JSON REST API exists for external clients.
> 2. `OAuthJumphostProvider.open_device_session()` is unimplemented and raises `NotImplementedError`.

### 5.1 HTTP Endpoints

| Method | Path | Access | Request Query / Form Parameters | Response / Behavior |
|---|---|---|---|---|
| `GET` | `/healthz` | Public | None | `200 OK` JSON: `{"status": "ok"}` |
| `GET, POST` | `/auth/login` | Public | Query: `next` (optional). Form: `username`, `password`, `remember`, `csrf_token` | `200` login HTML; `302` on success; `429` after 5 failed attempts/60s per IP |
| `POST` | `/auth/logout` | `@login_required` | Form: `csrf_token` | `302` redirect to `/auth/login` |
| `GET, POST` | `/auth/account` | `@login_required` | Form: `jumphost_username`, `current_password`, `new_password`, `confirm_password`, `csrf_token` | `200` form or `302` redirect updating profile/password |
| `GET, POST` | `/` | `@login_required` | Query (`GET`): `run_id` (int), `status` (`ALL`\|`FLAGGED`\|`OK`\|`WARN`\|`ALERT`\|`DOWN`\|`ERROR`), `q` (search string). Form (`POST`): `device_name`, `jumphost_username`, `jumphost_password`, `device_username`, `device_password`, `only_interfaces`, `bulk_mode`, `demo_mode`, `csrf_token` | `GET`: `200` query form + filtered snapshot table (`404` if `run_id` missing). `POST`: runs extraction and `302` redirects to `/?run_id=<new_id>` |
| `GET` | `/runs` | `@login_required` | None | `200` HTML table of latest 100 `CollectionRun` rows |
| `GET` | `/runs/<int:run_id>/csv` | `@login_required` | Path: `run_id` | `200` `text/csv` attachment (`<device>_run_<id>.csv`) projected via `visible_columns()` |
| `GET` | `/compare` | `@login_required` | Query: `target_id` (int), `base_id` (int), `only_growing` (`"1"`) | `200` HTML counter-delta diff table for two runs of the same device |
| `GET` | `/admin/` | Admin-only | None | `200` Admin overview cards + latest 15 `AuditLog` rows (`403` if non-admin) |
| `GET, POST` | `/admin/columns` | Admin-only | Form (`POST`): `visible_<id>`, `position_<id>`, `label_<id>` for each `ColumnConfig`, `csrf_token` | `200` editor or `302` saving column layout |
| `POST` | `/admin/columns/group` | Admin-only | Form: `group` (`FieldGroupName`), `action` (`"show"`\|`"hide"`), `csrf_token` | `302` bulk-toggling group visibility |
| `POST` | `/admin/columns/reset` | Admin-only | Form: `csrf_token` | `302` restoring factory column order/labels/visibility |
| `GET, POST` | `/admin/thresholds` | Admin-only | Form (`POST`): `enabled_<id>`, `warn_<id>`, `alert_<id>`, optional `new_key`, `new_warn`, `new_alert`, `recompute_existing`, `csrf_token` | `200` editor or `302` saving thresholds (and recomputing stored snapshots if checked) |
| `POST` | `/admin/thresholds/reset` | Admin-only | Form: `csrf_token` | `302` restoring 14 `DEFAULT_THRESHOLDS` |
| `GET, POST` | `/admin/sheets` | Admin-only | Form (`POST`): `spreadsheet_id`, `worksheet_name`, `publisher`, `enabled`, `all_columns`, `csrf_token` | `200` editor or `302` saving `SheetTarget` |
| `POST` | `/admin/sheets/test` | Admin-only | Form: `csrf_token` | `302` publishing latest run (or diagnostic row) to Google Sheets |
| `POST` | `/admin/regions/add` | Admin-only | Form: `site_code`, `region_name`, `csrf_token` | `302` upserting `RegionMapping` |
| `POST` | `/admin/regions/<int:region_id>/delete` | Admin-only | Path: `region_id`; Form: `csrf_token` | `302` deleting `RegionMapping` |
| `GET, POST` | `/admin/users` | Admin-only | Form (`POST`): `username`, `password`, `jumphost_username`, `is_admin`, `csrf_token` | `200` user list + latest 100 `AuditLog` entries, or `302` creating user |
| `POST` | `/admin/users/<int:user_id>/toggle` | Admin-only | Path: `user_id`; Form: `field` (`"active"`\|`"is_admin"`), `csrf_token` | `302` toggling user status/role |

### 5.2 Python Module Public APIs & Usage Examples

#### Jumphost Provider & Juniper Collector ([collector/jumphost_provider.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/jumphost_provider.py), [collector/juniper_client.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/juniper_client.py))
- `get_provider(config: dict) -> JumphostProvider`: Selects `"ssh"` or `"oauth"` from `config["JUMPHOST_PROVIDER"]`.
- `JumphostProvider.open_device_session(device: str, jumphost_creds: Credentials, device_creds: Optional[Credentials] = None) -> DeviceSession`
- `DeviceSession.run(command: str, timeout: Optional[int] = None) -> str`
- `JuniperClient(session: DeviceSession, prefixes: Iterable[str] = ("ge-", "xe-", "et-", "ae"), progress: Optional[Callable[[int, int, str], None]] = None).collect(bulk: bool = False, only: Optional[Iterable[str]] = None) -> DeviceCollection`

```python
from collector.jumphost_provider import Credentials, get_provider
from collector.juniper_client import JuniperClient

creds = Credentials(username="aakash.shrestha1", password=request_password)
provider = get_provider(app.config)
try:
    with provider.open_device_session("jnpr-klpr-01", creds) as session:
        collection = JuniperClient(session).collect(bulk=False, only=["ae21", "et-0/0/0"])
finally:
    creds.wipe()
```

#### Parser, Normalizer & Delta Engine ([collector/parser.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/parser.py), [collector/normalizer.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/normalizer.py), [collector/delta.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/delta.py))
- `extract_json(raw: str) -> Dict[str, Any]` (raises `ParseError`)
- `parse_descriptions(raw: str) -> List[InterfaceDescription]`
- `parse_extensive(raw: str) -> List[InterfaceErrors]`
- `parse_hostname(raw: str) -> Optional[str]`
- `normalize_collection(collection: DeviceCollection, rules: Optional[Iterable[ThresholdRule]] = None, region_map: Optional[Mapping[str, str]] = None, timestamp: Optional[datetime] = None) -> List[Dict[str, Any]]`
- `evaluate_status(row: Mapping[str, Any], rules: Iterable[ThresholdRule]) -> Tuple[str, List[str]]`
- `project_row(row: Mapping[str, Any], column_keys: Iterable[str]) -> List[Any]`
- `compute_run_deltas(base_rows: Sequence[Mapping[str, Any]], target_rows: Sequence[Mapping[str, Any]], keys: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]`

#### Orchestration Service & Google Sheets Publisher ([collector/service.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/service.py), [publishers/gsheets.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/publishers/gsheets.py))
- `validate_device_name(raw: str) -> str` (raises `InvalidDeviceName`)
- `run_collection(*, device_name: str, jumphost_creds: Credentials, device_creds: Optional[Credentials] = None, user: Optional[User] = None, bulk: bool = False, only_interfaces: Optional[Iterable[str]] = None, provider: Optional[JumphostProvider] = None) -> CollectionRun`
- `publish_rows(rows: Sequence[Mapping[str, Any]], *, columns: Sequence[Tuple[str, str]], publisher: str, spreadsheet_id: str, worksheet_name: str, credentials_file: str = "", webhook_url: str = "", webhook_token: str = "") -> str` (raises `PublishError`)

```python
from collector.jumphost_provider import Credentials
from collector.providers.sample_jumphost import SampleJumphostProvider
from collector.service import run_collection

run = run_collection(
    device_name="jnpr-klpr-01",
    jumphost_creds=Credentials(username="noc_op"),
    user=current_user,
    provider=SampleJumphostProvider(),
)
```

#### Flask CLI Management Commands ([app/__init__.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/__init__.py))
```powershell
flask --app run create-admin <username>   # Prompts interactively for >= 10-char password
flask --app run seed                      # Idempotently seeds missing columns/thresholds/sheet_target
```

---

## 6. User Interface (UI) Outline

> **Note on UI Architecture:**
> All screens are server-rendered Jinja2 HTML templates styled by [app/static/style.css](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/static/style.css) using a dense engineering theme (`max-width: 1480px`, sticky table headers, `tabular-nums` right-aligned counter cells, and color-coded Status Flag badges). There is no client-side JavaScript SPA or real-time polling progress bar.

### 6.1 Global Navigation Bar ([app/templates/base.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/base.html))
- Dark top bar (`#111827`) displaying brand title **Juniper CRC & Error Portal**.
- Authenticated links: `Device Query` (`/`), `Delta Compare` (`/compare`), `Run History` (`/runs`), conditional purple `Admin Panel` pill (`/admin/`, rendered only when `current_user.is_admin`), `Account (<username>)` (`/auth/account`), and a CSRF-protected `Sign Out` button.
- Flash notification area below the top bar supporting `success`, `warning`, `danger`, and `info` banners.

### 6.2 Operator Portal Screens
1. **Sign In ([app/templates/auth/login.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/auth/login.html)):** Centered 460px card with `Username`, `Password`, `Keep me signed in` checkbox, and security note clarifying SSH credentials are never stored.
2. **Account Settings ([app/templates/auth/account.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/auth/account.html)):** Centered card displaying username, `Admin` badge (if applicable), `Default Jumphost Username` input, and `Change Portal Password` section.
3. **Device Query & Results Table ([app/templates/portal/index.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/portal/index.html)):**

```text
+-----------------------------------------------------------------------------------+
| Query Juniper Device Interface Errors                                             |
| Active Jumphost: jumphost.wlink.com.np:3128 (provider: ssh)                       |
| [Device Host/IP]  [Jumphost User]  [Jumphost Password]  [Interface Filter]        |
| > Separate router credentials & collection options (Bulk mode / Demo mode)        |
| [Extract Interface Errors]                                                        |
+-----------------------------------------------------------------------------------+
| Run #10 -- jnpr-klpr-01 (jnpr-klpr-01_MX960)                                      |
| [OK: 74] [WARN: 15] [ALERT: 3] [DOWN: 0] [ERROR: 0] [Compare vs #9] [Download CSV]|
| [Status Dropdown: All/Flagged/ALERT...] [Search box...] [Apply Filter]            |
| +-------------------------------------------------------------------------------+ |
| | Timestamp | Device | ... | Interface | Description | input-crc-errors | Flag  | |
| |-----------+--------+-----+-----------+-------------+------------------+-------| |
| | 2026-...  | jnpr.. | ... | et-0/0/0  | bras...[ae21]|              12 | WARN  | |
| | 2026-...  | jnpr.. | ... | ae21      | bras_WAN    |              n/a | OK    | |
| +-------------------------------------------------------------------------------+ |
+-----------------------------------------------------------------------------------+
```
   - Unsupported counters (`None`) render as muted `n/a` (never `0`).
   - Hovering over a `Status Flag` badge displays a native tooltip containing semicolon-joined `_status_reasons`.
4. **Snapshot Counter-Delta Compare ([app/templates/portal/compare.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/portal/compare.html)):**
   - Selectors for **Baseline Snapshot (Older)** and **Target Snapshot (Newer)** scoped to runs of the active device, plus a **Hide STABLE ports** checkbox.
   - Summary badges (`GROWING`, `RESET`, `NEW`, `STABLE`) and a 7-column comparison table (`Delta State`, `Current Flag`, `Interface`, `Bundle (AE)`, `Description`, `Interval (s)`, `Counter Increases Between Snapshots`).
5. **Run History ([app/templates/portal/runs.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/portal/runs.html)):**
   - Lists latest 100 runs with `Run ID`, `Started (UTC)`, `Device`, `Operator`, `Status`, `Interfaces`, `Google Sheets Status`, and `View Table` / `CSV` action buttons.

### 6.3 Separate Admin Panel Screens ([app/templates/admin/_layout.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/admin/_layout.html))
Shared horizontal sub-navigation bar across 5 tabs:
1. **Overview ([dashboard.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/admin/dashboard.html)):** 4 KPI summary cards (`Portal Columns`, `Status Thresholds`, `Google Sheets Target`, `Portal Accounts`) + 15-row recent `AuditLog` table.
2. **Columns & Field Groups ([columns.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/admin/columns.html)):** Top card with `Show All` / `Hide All` buttons per field group and `Reset All Columns to Factory Defaults`; bottom card with a bulk form editing `Visible` checkbox, `Order` number, `Field Group`, `Canonical Key`, and `Display Label` for every column.
3. **Status Flag Thresholds ([thresholds.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/admin/thresholds.html)):** Editable table of `Enabled`, `Counter Key`, `WARN (>=)`, `ALERT (>=)` inputs, a sub-form to add a threshold for unconfigured counters, a checkbox to re-evaluate existing database snapshots immediately, and a `Reset to Defaults` button.
4. **Google Sheets & Regions ([sheets.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/admin/sheets.html)):** Top card showing read-only presence of `service_account.json` and `.env` webhook URL, form inputs for `Spreadsheet ID or URL`, `Worksheet Tab Name`, `Transport Mode`, `enabled`, `all_columns`, and `Test Google Sheets Connection Now` button; bottom card for adding and deleting `site_code -> region_name` mappings.
5. **Users & Audit Log ([users.html](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/templates/admin/users.html)):** User creation card, registered users table with `Disable/Enable` and `Make Admin/Revoke Admin` buttons (disabled on the active admin's own row), and a 100-row `AuditLog` table.

---

## 7. Non-Functional Requirements

### 7.1 Security
- **Zero Persistent SSH Secrets:** Jumphost/router passwords are excluded from `.env`, excluded from `Credentials.__repr__`, never logged, and explicitly dereferenced via `Credentials.wipe()` before database or Google Sheets I/O begins.
- **HTTP Hardening:** Every response sets `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, and `Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'`.
- **Session & CSRF Protection:** `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = "Lax"`, `REMEMBER_COOKIE_HTTPONLY = True`, `login_manager.session_protection = "strong"`, and global `CSRFProtect` across all `POST` endpoints. In development without `FLASK_SECRET_KEY`, a persistent secret is generated once in `instance/secret_key` so sessions survive restarts.
- **Injection Defenses:** Strict regex allowlists on `device_name` and `interface` names prevent CLI/SSH argument injection; Jinja2 autoescaping prevents XSS; `safe_cell()` + `value_input_option="RAW"` prevent CSV/Google Sheets formula injection.
- **Webhook Hardening:** [google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs) supports shared-token authentication (`WEBHOOK_TOKEN` vs `GOOGLE_APPS_SCRIPT_WEBHOOK_TOKEN`) and pins email alerts strictly to `ALERT_EMAIL_TO` in Script Properties to prevent open-relay abuse.

### 7.2 Performance & Router Protection
- **Single-Login CLI Multiplexing:** `SSHDeviceSession` reuses a single `invoke_shell` session across all commands for a router, eliminating repeated TACACS/RADIUS authentications and `mgd` process churn on Junos Routing Engines.
- **Bulk Collection Option:** Operators can select `bulk_mode` (`show interfaces extensive | display json`) to fetch all counters in one CLI round-trip instead of `N` per-interface commands.
- **Batch Sheet Writes & DB Indexing:** Google Sheets rows are written in a single batch (`append_rows` / `Range.setValues`), and `interface_snapshots` indexes `run_id`, `timestamp`, `region`, `bundle`, `status_flag`, and `(device_id, interface, timestamp)`.

### 7.3 Reliability & Maintainability
- **System-of-Record Isolation:** Snapshots commit to SQLAlchemy even when Google Sheets is disabled or unreachable, and individual interface CLI errors produce `PARTIAL` runs rather than losing healthy interface rows.
- **Schema-Free Counter Extensibility:** Counter values live in `InterfaceSnapshot.counters` (`JSON`) driven by `collector.parser.FIELD_GROUPS`. Adding a counter to `FIELD_GROUPS` automatically seeds a new hidden `ColumnConfig` row on startup (`seed_defaults`) without requiring an `ALTER TABLE` migration.

---

## 8. Assumptions and Uncertainties

The following items could not be fully determined from source code alone or represent incomplete/placeholder areas flagged for team review before production rollout:

1. **OAuth Jumphost Broker Specification (Incomplete Stub):** [collector/providers/oauth_jumphost.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/collector/providers/oauth_jumphost.py) raises `NotImplementedError`. The OAuth authorization grant flow, broker base URL, token header format, and command execution transport (REST vs WebSocket vs SSH certificate) must be specified before switching `JUMPHOST_PROVIDER=oauth`.
2. **Jumphost TCP Forwarding Requirement:** `SSHJumphostProvider` assumes `jumphost.wlink.com.np:3128` permits SSH `direct-tcpip` port forwarding (`AllowTcpForwarding yes`) and can resolve target router hostnames via DNS. Routers not in jumphost DNS must be queried by IP address.
3. **AE Bundle Membership Heuristic:** Bundle membership for physical member ports (e.g., `et-0/0/0` -> `ae21`) is inferred solely from a `[aeNN]` substring in the interface's configured description (`bundle_from_description`), not from `show lacp interfaces`. Ports lacking `[aeNN]` in their description will show an empty `Bundle (AE)` column even if bound to an AE in Junos configuration.
4. **Hostname-to-Region Naming Convention:** `detect_region()` assumes router hostnames follow `<vendor>-<site>-<digits>` (e.g., `jnpr-klpr-01`). Devices with non-conforming hostnames resolve to `"UNKNOWN"`.
5. **Synchronous HTTP Request Execution:** `run_collection()` executes synchronously inside the `POST /` Flask request thread (`SSH_CONNECT_TIMEOUT=15s`, `SSH_COMMAND_TIMEOUT=60s` per command). On large chassis in per-interface mode, total request time may exceed reverse-proxy HTTP timeouts (typically 30–60s) unless `bulk_mode` or a background task queue is used.
6. **Single-Process Login Rate Limiter & Schema Management:** `_failed_logins` in [app/auth/routes.py](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/app/auth/routes.py) is stored in process memory (not shared across multi-worker Gunicorn deployments), and database initialization relies on `db.create_all()` without Alembic/Flask-Migrate migration scripts.
7. **Unwired Alerting & Summary Environment Variables:** Legacy variables in `.env` (`ALERT_EMAIL_TO`, `SMTP_*`, `GSHEET_SUMMARY_WORKSHEET`), the `alert_html_body` branch in [google_apps_script_bridge.gs](file:///c:/Users/mrskeleton/Desktop/Python%20CRC%20page/google_apps_script_bridge.gs), and the `JuniperClient.progress` callback are present as hooks/templates but are not currently invoked by the Flask collection pipeline.
