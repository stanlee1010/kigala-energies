# CLAUDE.md — Kigala Energies Petrol Station Management System

Guidance for Claude Code when working in this repository. The system is ONLY for a
petrol/oil station — never add hotel, shop or restaurant modules.

## Commands (run from `petrol_station/`, interpreter `../.venv/Scripts/python.exe`)

- Dev server with reload: `..\.venv\Scripts\python.exe -m backend.app` → http://127.0.0.1:5000
- Station server: `..\.venv\Scripts\python.exe serve.py` → http://127.0.0.1:8000 (this computer only: plain HTTP;
  phones use the HTTPS site; `HOST=0.0.0.0` opens it to the Wi-Fi — audit F-08)
- Tests: `..\.venv\Scripts\python.exe -m pytest -q tests -p no:cacheprovider`
- Run background checks once: `..\.venv\Scripts\python.exe -m flask --app backend.app check`
- Regenerate `database/schema.sql` after model changes (see how it was produced: CreateTable over `db.metadata.sorted_tables`, PostgreSQL dialect)

Local DB is SQLite at `petrol_station/database/petrol_station.db`; production uses `DATABASE_URL` (PostgreSQL/MySQL).
Tables are created by `db.create_all()` in `services/bootstrap.py`; the first run seeds station, fuels, 3 pumps,
thresholds, expense categories and the `manager` account (must change password).

Training portal: `serve_demo.py` (port 8001) sets `DEMO_MODE=true`, its own DB `database/training.db` and session
cookie `training_session`. Practice data comes from `services/demo.py` (built through the real services). Anything
that resets or simulates must check `DEMO_MODE` (see `routes/demo.py::_require_demo`) — never allow it on the real portal.
Online, training is a separate Vercel project `kigala-energies-training` (own Neon DB, `DEMO_MODE=true`). It copies the
real set-up from the real site's `GET /api/demo/setup` using the shared `TRAINING_SYNC_TOKEN` (never the real database
password); the real login page's button goes to `TRAINING_URL`. Practice data is built under `bootstrap.training_lock()`.
Deploy it from `petrol_station/` with `VERCEL_PROJECT_ID` set to that project.

## Architecture

- `backend/calculations/` — pure functions, no Flask: `fuel.py` (sold/revenue/closing stock), `periods.py`
  (first Wednesday, period bounds), `costing.py` (perpetual weighted-average cost). Unit-test these directly.
- `backend/services/` — business logic using the DB: `shifts.py` (windows, current/previous, generation),
  `stock.py` (per-shift tank rows, mismatch alerts), `finance.py` (P&L + chart series), `periods.py`
  (first-Wednesday rollover, price review), `monitor.py` (idempotent checks), `alerts.py` (dedupe by `dedupe_key`),
  `audit.py` (every important change), `clock.py` (authoritative server time in station timezone).
- `backend/routes/` — thin JSON endpoints; raise `ApiError` for user-facing errors; always `audit.log(...)` on
  writes; commit at the end of the request.
- `frontend/` — plain HTML + external CSS + vanilla JS, no build step. Every page calls
  `App.init({role, title})` from `js/app.js`, which renders the shell and guards the role. Page logic lives in
  `js/pages/*.js`. CSP forbids inline scripts: never add `<script>` blocks or `onclick=` attributes, and
  scripts come from this site only (Chart.js is kept in `js/vendor/` with its integrity hash).
  Pages open as in the hotel system: every page with the menu keeps `<link rel="expect" href="#page-drawn"
  blocking="render">` in its head and `<div id="page-drawn" hidden></div>` after its last script, so the
  first frame already has the menu and top bar, with the menu scrolled where it was
  (`app.js::keepMenuScroll`). `<main class="content">` shows at once, with "Loading…" where data is
  still coming. Nothing fades (owner's choice, 13 Dec 2026). The menu counters, manager prompts, once-a-minute login
  check and clock wait for the page's own data (`App.afterPageData`): the server answers only a few
  requests at a time. `sw.js` looks up saved files by their exact address (never `ignoreSearch`, which
  reads every saved file).
  One request per page: `App.api` joins the GETs asked for at the same moment into one
  `GET /api/batch?p=…` (`backend/routes/batch.py`, at most 12 parts, login needed; files such as
  attachments and report downloads, and the `/api/demo/*` addresses used before login, go alone). On
  Vercel, requests sent at the same moment start extra copies of the function (2–3 s each to start;
  measured 13 Dec 2026: 5 at once took 0.65–3 s, one alone 0.2 s), so one request is much faster there.
  Each part runs through the full request pipeline, so login, permissions, rate
  limits (each part counts), idle log-out and errors are exactly as when asked alone; nothing is cached.
  Online (Postgres) up to 5 parts are answered at the same time, each in its own thread with its own
  app context and database connection (`AT_ONCE`); on SQLite one after another (`BATCH_AT_ONCE` overrides).
  So a page asks for its opening data together (`Promise.all`, or start a request before an `await`);
  only data that needs an earlier answer takes a second request. `sw.js::together` keeps each part
  under its own address with the same `NOT_KEPT` list, so private figures never stay on the device.
  Start-up info (`/api/auth/me`, `/api/settings`, `/api/time`) comes in one request via `App.fetchStart`
  when the site opens (`index.js`) and right after sign-in (`login.js`), so the first page draws at
  once; the sign-in page wakes the server and database again when someone comes back to a page left
  open (online `/healthz` is answered by Vercel's CDN, so it wakes neither).

## Business invariants — do not break

1. Business date/time comes from `services/clock.py` (server clock + station timezone), never the browser.
2. Reporting periods run first Wednesday → day before next first Wednesday; rollover is automatic in
   `ensure_periods()`; price changes are never automatic — the manager must KEEP or UPDATE each fuel.
3. Refill statuses: DRAFT, AWAITING_CONFIRMATION (staff-editable) → CONFIRMED (locked for staff) →
   APPROVED / FLAGGED / CORRECTED (manager only, with reason). Each confirm/return/correction writes a
   `refill_confirmations` row.
4. `calculated_closing_stock = opening + refilled − sold + adjustments`; previous closing (dip if present) is the
   next shift's expected opening.
5. COGS uses weighted-average cost; never expense a whole refill on the day it arrives.
6. Shifts are unique on (station_id, shift_date, shift_type); generation must never duplicate.
   Shift types are data (`shift_definitions`), never hard-coded: each active type ends when the next starts;
   order within a day is `Shift.sequence` (never sort by shift_type). Switching a type off CANCELS its
   not-yet-started shifts (never deletes). Staff with a regular shift (`users.default_shift_definition_id`)
   are auto-assigned with `shift_staff.source='ROSTER'`; MANUAL assignments are never moved automatically.
   Schema changes to existing tables go in `services/migrations.py` (idempotent, backs up SQLite first).
7. Staff cannot change prices, approved/confirmed refills, closed shifts, settings or other staff's records.
8. Financial records are never hard-deleted by staff; use status changes (VOID, CANCELLED, is_active=false).
9. Money is `Decimal` in the backend (`calculations.D`, `money`, `litres`) — never float arithmetic.
10. Several locations: every record carries `station_id`. Roles: STAFF (one station), MANAGER (stations in
    `user_stations`; `users.station_id` = the station being worked on, switched via `POST /api/auth/station`),
    DIRECTOR (all stations; read-only sales/profit dashboard + adds/removes managers and stations in
    `routes/director.py`). Managers create STAFF only. Access checks live in `services/stations.py`.
11. Speed online (each database query is a trip over the network): never run the station checks inside
    another request (pages send `POST /api/checks` once shown; `monitor.run_checks_if_due` runs them at
    most once a minute for every copy of the app). In list routes build the reply before
    `db.session.commit()` (a commit forgets loaded rows, so serialising afterwards reloads them one by
    one), and fetch per-row totals for all rows in one grouped query. `tests/test_speed.py` counts queries.

## Requirement → code map

| Requirement | Where |
|---|---|
| Staff accounts, disable, reset password, activity | `routes/users.py`, `frontend/manager/staff.html` |
| Staff sign-in details made by the system: `first.last@STAFF_EMAIL_DOMAIN` (default kigalaenergy.com; a sign-in name, no mailbox) + random temporary password, returned once (create, reset, `POST /api/users/new-sign-ins` for staff with older typed usernames); typed usernames/passwords are refused (409, a page saved before the change); managers are still added by the director with a typed username | `services/accounts.py`, `routes/users.py::give_sign_in`, `manager-staff.js::showSignIns`; tests add staff with `conftest.add_staff` |
| Messages: staff → colleagues and managers of their station; managers → anyone at their stations and the director; director → managers ("All managers"); private, not in the audit log; inbox opened = read | `services/messages.py` (who may write to whom), `routes/messages.py`, tables `messages`/`message_recipients`, `messages.html`, `messages.js` |
| Menu counters: unread messages (all) and a manager's NEW warnings, one `GET /api/counts` (a `BACKGROUND_ENDPOINTS` request), after the page's own data, then every 2 minutes while a page is on screen | `routes/messages.py::counts`, `app.js::App.refreshCounts` |
| Warnings "Mark all read": per manager per station (`warnings_read.upto_id`); only stops them counting as new, never resolves them (S-01) | `routes/alerts.py::read_all_warnings`/`new_warnings`, `manager-alerts.js` |
| Shifts, auto daily Morning/Night, assignment, approve/flag | `services/shifts.py`, `routes/shifts.py`, `manager-shifts.js` |
| Shift types (Morning/Afternoon/Night), presets, roster | `services/shifts.py`, `services/roster.py`, `routes/roster.py`, Shifts page |
| People per shift + one person per pump | `shift_definitions.staff_needed` (upgrade_005), `routes/shifts.py::_assigned_pump_ids/_set_pumps/_pump_choice`, `PUT /api/shifts/<id>/my-pumps`, pump picker in `staff-shift.js`; training portal copies it and makes that many trainees per shift (`services/demo.py`) |
| Pumps (not hard-coded), fuel types | `routes/pumps.py`, `manager-pumps.js` |
| Pump readings, INVALID METER READING | `routes/shifts.py::save_reading`, `staff-shift.js` |
| Refill entry + confirmation + lock | `routes/refills.py`, `staff/refill.html`, `staff-refill.js` |
| Refill not reconciled / stock not updated | `services/monitor.py::check_refill_reconciliation` |
| Stock mismatch between shifts | `services/stock.py::set_opening_stock` |
| Low stock thresholds | `monitor.check_low_stock`, `manager-stock.js` |
| Prices + history + first-Wednesday review | `routes/fuel.py`, `App.showPriceReview` in `app.js` |
| Expenses + receipts (category in own words, suggested) | `routes/expenses.py`, `App.expenseForm` in `app.js` |
| Capital: profit from selling vs buying price (manager only) | `routes/capital.py`, `manager-capital.js` |
| Director portal: sales/profit by location or all, managers, stations | `routes/director.py`, `frontend/director/` |
| Several locations, manager station switcher, worker location | `services/stations.py`, `routes/users.py`, `app.js` |
| Online money, cash, day money (staff: online only) | `services/cash.py`, `routes/shifts.py` |
| Tanks (levels, capacity, per-pump breakdown) | `services/tanks.py`, `routes/tanks.py`, `manager-stock.js` |
| Deposits / expected shift money | `routes/shifts.py::record_deposit` |
| Monthly P&L notification | `services/periods.py`, dashboard banner in `dashboard.js` |
| Graphs daily/weekly/monthly/yearly | `services/finance.py::chart_series`, `dashboard.js` (Chart.js) |
| Reports + PDF/Excel | `reports/builder.py`, `reports/exporters.py`, `routes/reports.py` |
| Audit log | `services/audit.py`, `routes/alerts.py::audit_log` |
| Which warnings are urgent (manager's choice) | `services/alerts.py` (`WARNING_KINDS` usual urgency, `ALWAYS_URGENT`, applied in `raise_alert`; setting `urgent_warnings`), `GET/PUT /api/alerts/urgency`, Settings card; urgent = CRITICAL: listed first, red; the menu counter (new warnings) is red while a new one is urgent |
| API rate limit (per device `API_RATE_LIMIT` + per signed-in account `API_USER_RATE_LIMIT`), device blocking, wrong-password waits | `services/guard.py::check_api_request`, `services/ratelimit.py` (memory, or DB tables `rate_counters`/`ip_blocks` when `SHARED_RATE_LIMITS`, default on Vercel), `auth/routes.py::login` (waits per username+device in `login_failures`, also for unknown usernames; 20 in an hour locks the username everywhere) |
| 2-step login (manager/director; required when `REQUIRE_TWO_STEP`) | `services/twostep.py` (TOTP, QR drawn by reportlab; keys stored encrypted with `TWO_STEP_KEY` via `seal`/`unseal`), `auth/routes.py` (`/login/code` with a signed ticket, `/two-step/*`), table `two_step_logins`, director "Reset 2-step", remembered devices (the code is asked once per phone/computer, then again only after `REMEMBER_DAYS` = 30 days without a sign-in there; HttpOnly cookie `kigala_device` on `/api/auth/login`, table `remembered_devices` keeps only its SHA-256; forgotten when the password changes, 2-step is turned off/reset or turned on again: `auth/routes.py::_remembered`, `_remember`, `forget_devices`), `flask reset-two-step <username>`, Change password page; `auth/__init__.py::_blocked` allows only `TWO_STEP_SETUP_ENDPOINTS` until it is on; wrong passwords on account screens count like wrong logins (`auth/routes.py::confirm_password`) |
| Sessions, logout, first-login password change | `auth/__init__.py` (server-side `user_sessions` ended at logout; temporary password allows only `FIRST_LOGIN_ENDPOINTS`), `common.validate_password` (8+ with a capital, a number and a special character; 10+ for managers/director; same rule in `validation.js`) |
| Security audits (25 Oct 2026 F-01..F-15, Dec 2026 S-01..S-12) | `SECURITY-AUDIT.md`, `tests/test_audit_fixes.py`, `tests/test_security_fixes.py`. Keep `petrol_station/public/` (only README): without it Vercel publishes the server code. On the internet `app.py::check_production_secrets` refuses example passwords and short keys |
| Director oversight: self-approved expenses, money/fuel warnings resolved by hand, sensitive changes, all warnings, audit log of every location | `routes/oversight.py` (`/api/director/checks`, `/alerts`, `/audit`, `/to-check`, `/alerts/<id>/checked`, `/check-amount`, `/audit-check`; add new money-moving audit actions to `SENSITIVE_ACTIONS`), `director-oversight.js`, director menu counter `App.refreshCheckCount` |
| Director told straight away ("To check", alert type `DIRECTOR_CHECK`): a manager's own approved expenses of one day, or a cash/fuel warning a manager closes, from `director_check_amount` (TZS 200,000; director-only setting, hidden from managers) | `services/director_checks.py` (call `expense_saved` wherever an expense is saved, `warning_resolved` when a warning is closed); managers' alert lists leave out `DIRECTOR_KINDS` |
| Audit log fingerprints (add-only `audit_seals`, chained SHA-256; sealed by `monitor.run_checks` once entries are a minute old) | `services/audit_chain.py` (`seal_new`, `verify`); never UPDATE or DELETE `audit_logs`/`audit_seals` (online they are REVOKEd) |
| Idle logout: managers/director after `IDLE_MINUTES` (30) without use | `auth/__init__.py::_left_idle` (`user_sessions.last_seen_at`; `BACKGROUND_ENDPOINTS` — the clock, the station checks, the menu counters — do not count), `app.js::watchUse` (typing/clicking tells the server), login page `?idle=1` |
| Starting passwords of a new install: random unless `MANAGER_PASSWORD`/`DIRECTOR_PASSWORD`, shown once | `services/first_login.py` (`database/FIRST-LOGIN.txt`, git-ignored, deleted once changed); tests use `TestConfig` passwords |
| Receipt uploads: limits per person per 24 h, free-disk guard, photos re-saved without hidden details (iPhone HEIC saved as JPEG via `pillow-heif`), unused uploads removed after 4 days | `services/receipts.py` (called by `routes/expenses.py::upload` and `monitor.run_checks`) |
| Station computer backups | `services/backup.py`, `flask backup` / `backup.bat [folder]` (nightly Task Scheduler task "Kigala Energies backup"), `BACKUP_DIR` off this disk |
| Tests that depend on the time of day | `tests/conftest.py::business_clock_at` / `daytime` fixture (a night shift belongs to the day it started) |
| Packages | `requirements.txt`: every package at an exact version, including those pulled in by others (`test_owner_decisions.py::test_every_package_is_pinned`) |
| Offline saves (outbox) + page copies | `App.api`/`App.flushOutbox` in `app.js` (only whole-record PUTs are queued; each carries an `Idempotency-Key`, applied once via `processed_requests` in `app.py::apply_each_save_once`, only on the `SAVED_ONCE` saves, only for a signed-in person, kept per person; a new offline save goes in both `QUEUEABLE` (app.js) and `SAVED_ONCE` (app.py); refused saves kept in a "could not be sent" list; `X-Saved-At` = typed time in SERVER time (phone keeps its offset from `/api/time`), checked by `common.saved_at`; `based_on`/`was` values make the server refuse overwriting newer changes via `common.check_unchanged`), `frontend/sw.js` (page files from saved copies, refreshed when the `X-App-Version` header changes; new pages must be added to `PRECACHE`), `manifest.webmanifest` (installable; `navigator.storage.persist`) |
| Salaries: manager sets salary, money taken is deducted; staff see their own | `routes/salaries.py`, `models/salary.py` (`salary_months` carries forward, a month below zero is deducted from the next via `owed_from_before`, `salary_advances` VOID not deleted), `manager-salaries.js`, `staff-salary.js` |
| Expense sheet (Matumizi) | `App.expenseSheet` in `app.js`, `routes/expenses.py::_save_sheet` |
| Government payments (taxes, levies, licences): first + final reminder before the deadline, overdue after, until paid; repeating ones get the next deadline when paid | `models/government.py`, `calculations/deadlines.py` (stages, next deadline), `services/government.py` (warnings `GOVERNMENT_PAYMENT_DUE` / `GOVERNMENT_PAYMENT_DEADLINE`, run by `monitor.run_checks`; cleared only by paying or cancelling), `routes/government.py`, `manager-government.js` |
