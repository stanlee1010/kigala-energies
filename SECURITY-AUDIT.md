# Security audit

Two reviews of the Kigala Energies petrol station system. Each finding has a regression test, so a
later change cannot quietly undo the fix.

- 25 Oct 2026: findings F-01 to F-15. Tests are in `petrol_station/tests/test_audit_fixes.py` and
  `test_security.py`.
- Dec 2026: findings S-01 to S-12, plus the owner's decisions on the open questions. Tests are in
  `petrol_station/tests/test_security_fixes.py` and `test_owner_decisions.py`.

## Who would attack this system

1. **Staff or a manager stealing cash or fuel.** This is the most likely loss at a petrol station.
2. **Bots on the internet** trying default and leaked passwords against the online site.
3. **Someone using the same computer or phone** after a manager.
4. **Ransomware, theft or a dead disk** on the station computer.

## Review of Dec 2026 (S-01 to S-12)

| # | Risk | Priority | Status |
|---|---|---|---|
| S-01 | A manager could hide cash or stock losses from the director | High | Fixed |
| S-02 | Known starting passwords and a weak secret key | High | Fixed |
| S-03 | 2-step login optional for the director and managers | High | Fixed; required online since 6 Dec 2026 |
| S-04 | No automatic backup of the station database | High | Fixed; nightly task registered |
| S-05 | Unlimited receipt uploads could fill the disk | Medium | Fixed |
| S-06 | Manager data left in the browser on shared computers | Medium | Fixed |
| S-07 | Unlimited password guessing behind a stolen session | Low to medium | Fixed |
| S-08 | 2-step keys stored unencrypted | Low | Fixed; `TWO_STEP_KEY` set online since 6 Dec 2026 |
| S-09 | Currency setting shown as HTML | Low | Fixed |
| S-10 | A negative `limit` loaded the whole audit log | Low | Fixed |
| S-11 | Station server offered over Wi-Fi without HTTPS | Low | Fixed |
| S-12 | Package versions not fully pinned | Low | Fixed |

### S-01: managers could hide losses

**Risk.** A manager approves their own expenses, corrects refills and readings, changes prices and
resolves "cash short" or "stock mismatch" warnings with any note. A manager could also make those
warnings "not urgent". The director saw only profit totals.

**Fix.**
- **Oversight page.** The director has a new **Oversight** page (`frontend/director/oversight.html`,
  `routes/oversight.py`) for one location or all, with three tabs:
  - **Things to check:**
    - items sent to the director straight away (see below);
    - expenses a manager both recorded and approved;
    - money and fuel warnings resolved by hand, with the note;
    - sensitive changes: price changes, corrections, reopened shifts, edited or voided expenses,
      settings, warning urgency, password and 2-step resets, and blocked devices.
  - **Warnings:** open and resolved, with who resolved each one.
  - **Audit log:** every recorded action, and a check that the log was not changed (see below).
- **Told straight away** (`services/director_checks.py`). The director gets an urgent "To check"
  item, with a red counter in the menu, when a manager:
  - approves their own expenses of TZS 200,000 or more in one day, whether one expense or several
    that add up to it; or
  - closes a cash or fuel warning worth that much: the cash difference, or litres × the current
    selling price.

  Managers never see these items or the amount (setting `director_check_amount`), so they cannot
  keep just under it. Only the director changes the amount, on the Oversight page.
- **Always urgent.** `DEPOSIT_DIFFERENCE`, `STOCK_MISMATCH` and `MISSING_STOCK_UPDATE` are always
  urgent (`ALWAYS_URGENT` in `services/alerts.py`), so a manager can't downgrade them.
- **Audit log fingerprints** (`services/audit_chain.py`).
  - Each log entry gets a SHA-256 fingerprint made from the entry and the fingerprint before it,
    kept in the add-only table `audit_seals`.
  - "Check the audit log" on the Oversight page lists entries changed, deleted or slipped in
    directly in the database.
  - Limits: someone who knows the method could recompute every fingerprint, and removing the
    newest entries with their seals leaves no trace. That is why the check shows the last sealed
    entry, and why the online database refuses changes to the log (see "Online audit log guard").

### S-02: known passwords and weak keys

**Fix.**
- A new install never uses a password written in the README. Unless `MANAGER_PASSWORD` and
  `DIRECTOR_PASSWORD` are set, a random password is made and shown once in the server window
  (`services/first_login.py`).
- On the station computer the passwords are also kept in `database/FIRST-LOGIN.txt`. The file is
  ignored by git and deletes itself once both passwords have been changed.
- `app.check_production_secrets` stops the app from starting when `APP_ENV=production` or on
  Vercel if any of these is true:
  - a starting password is an old example password;
  - `SECRET_KEY` is missing, an example value, or shorter than 32 characters;
  - `TWO_STEP_KEY` is set but shorter than 32 characters.

### S-03: required 2-step login

**Fix.** With `REQUIRE_TWO_STEP=true`, a manager or director without 2-step login can use only the
Change password page until it is turned on (`auth/__init__.py::_blocked`). Staff are not affected.

### S-04: backups

**Fix.**
- `flask --app backend.app backup` (or `backup.bat`) works as follows:
  - copies the SQLite database using SQLite's own backup method;
  - checks the copy;
  - copies new receipt files;
  - deletes copies older than `BACKUP_KEEP_DAYS` (30).
- Online databases (PostgreSQL) are refused, because the database host's restore points cover them.
- `backup.bat "<folder>"` saves to that folder. With no database on the computer it does nothing.

**Scheduled (Dec 2026).** The Windows task "Kigala Energies backup" runs `backup.bat
"F:\KigalaBackups"` every night at 02:30. If the computer was off at 02:30, it runs as soon as the
computer is back on.

Drive F: is on the same physical disk as C:. It protects against mistakes and a damaged database,
but not against a dead disk or ransomware. Move the copies to a USB drive or a synced cloud folder
by changing the task's argument.

At the time of writing, this computer has no station database yet, so there is nothing to copy
until the system is used here.

### S-05: receipt uploads

**Fix** (`services/receipts.py`, `routes/expenses.py::upload`):
- **Limits per person per 24 hours:**
  - staff: 30 files and 100 MB;
  - managers and the director: 150 files and 500 MB.
- **File size:** at most 10 MB per file.
- **Disk space:** uploads are refused when less than 1 GB would be left free.
- **Photos:** re-saved from their pixels only, at most 2400 pixels on the longest side, without the
  GPS location and other hidden details.
- **iPhone (HEIC) photos:** converted to JPEG (`pillow-heif`).
- **Unused uploads:** removed after 4 days. That is longer than the 3 days an offline save is
  accepted for.

### S-06: data left on shared computers

**Fix:**
- **Offline copies** (`frontend/sw.js`) never keep answers about:
  - salaries;
  - users;
  - the audit log;
  - capital;
  - government payments;
  - the director's figures.
- **Logged out:** every saved answer is deleted when the server answers "logged out". The cache
  version was raised to v5.
- **Page copies** (`frontend/js/app.js`, added Dec 2026 so pages open at once): the last view of a
  page is kept only in that browser tab (sessionStorage), for 20 minutes (less than the idle logout),
  never for the password page and never with typed passwords. Copies are deleted on log out, when the
  server answers "logged out", on switching station and when the tab is closed.
- **Idle logout:** managers and the director are logged out after 30 minutes without use
  (`IDLE_MINUTES`, `auth/__init__.py::_left_idle`).
  - The clock the page asks for every 5 minutes does not count as use.
  - Typing, clicking or scrolling does count (the page tells the server every few minutes), so
    filling in a long form never ends the session.
  - Staff are not affected.

### S-07: guessing behind a stolen session

**Fix.** A wrong current password on Change password and on the 2-step screens counts like a wrong
login (`auth/routes.py::confirm_password`):
- the 3rd and 4th wrong password in a row bring a wait;
- the 5th ends the session.

### S-08: 2-step keys in the database

**Fix.** With `TWO_STEP_KEY` set, authenticator-app keys are stored encrypted with Fernet, and keys
saved earlier are encrypted at the next start.

If `TWO_STEP_KEY` is lost or changed, everyone's 2-step login must be reset.

### S-09 to S-12

- **S-09:** the currency must be a 3-letter code, and it is escaped wherever it is shown.
- **S-10:** every `limit` is a whole number kept between 1 and the maximum (`common.limit_arg`).
- **S-11:** `start.bat` no longer advertises a plain-HTTP Wi-Fi address, and debug mode is refused
  on the network.
- **S-12:** every package, including those pulled in by others, is at an exact version
  (`requirements.txt`). The list was checked to install on Windows and Linux, and `pip-audit` found
  no known vulnerabilities. Hash checking was left out, so Dependabot updates still work.

### Checked and found safe

- Every route is limited to the user's own station.
- Anti-CSRF header.
- Content Security Policy: scripts from this site only. Chart.js is kept in the site (since Dec 2026),
  with its integrity hash.
- Uploads are checked by their real contents.
- Excel and PDF exports are escaped.
- No database query is built from user text.
- The training-portal token is compared in constant time.

### Settings added

| Setting | Default | Meaning |
|---|---|---|
| `REQUIRE_TWO_STEP` | `false` | Managers and the director must turn on 2-step login |
| `TWO_STEP_KEY` | empty | Encrypts 2-step keys (32+ random characters; keep a copy) |
| `IDLE_MINUTES` | `30` | Managers and the director are logged out after this long without use (0 = never) |
| `MANAGER_PASSWORD`, `DIRECTOR_PASSWORD` | empty | Starting passwords; empty = random, shown once |
| `BACKUP_DIR` | `database/backups/daily` | Where backups go (or the folder given to `backup.bat`) |
| `BACKUP_KEEP_DAYS` | `30` | How long copies are kept |
| `UPLOADS_PER_DAY`, `UPLOAD_MB_PER_DAY` | `30`, `100` | Staff upload limits per 24 hours |
| `MANAGER_UPLOADS_PER_DAY`, `MANAGER_UPLOAD_MB_PER_DAY` | `150`, `500` | Manager and director upload limits |
| `MIN_FREE_DISK_MB` | `1024` | Uploads are refused below this free space |
| `director_check_amount` (station setting) | `200000` | Director is told from this amount; changed on Oversight |

### Decisions by the owner (Dec 2026)

| Question | Decision |
|---|---|
| Director approval above an amount | Notify the director straight away (not block) from TZS 200,000 |
| Idle logout | 30 minutes, managers and the director |
| Upload limits | Keep the limits above |
| Always-urgent money and fuel warnings | Yes |
| Audit log fingerprints | Yes |
| Package list | Pin every package, no hashes |
| iPhone (HEIC) photos | Convert to JPEG |
| Starting passwords | Random, shown once |
| Night shift after midnight | Keep the rule (a shift counts on the day it started); tests use a fixed daytime clock |
| Required 2-step login online | Approved |
| `TWO_STEP_KEY` online | Approved |
| Online settings checked before deploying | Approved |
| Nightly backup | This computer, F:\KigalaBackups for now |
| Disk encryption (Device encryption) | Not now |
| Lock the online audit log | Approved; done with a database guard, because the REVOKE alone does not stop edits on Neon |
| Saving the work | Branch and pull request; merge after the online settings are checked |

### Done on 6 Dec 2026

- **Live site settings (Vercel, Production):**
  - new random `SECRET_KEY`, `MANAGER_PASSWORD` and `DIRECTOR_PASSWORD`;
  - `TWO_STEP_KEY` added;
  - `REQUIRE_TWO_STEP=true`.
  - Everyone was logged out once. Managers and the director set up an authenticator app at their
    next login.
- **`TWO_STEP_KEY`** is not marked Sensitive, so it can be viewed in Vercel and a copy kept in a
  password manager. If it is lost or changed, everyone's 2-step login must be reset.
- **Training site settings:** new random `SECRET_KEY`, `MANAGER_PASSWORD` and `DIRECTOR_PASSWORD`.
- **Deploys:** both sites were deployed from `main` after the pull request was merged.
- **Backup:** a nightly backup task on the owner's computer, at 02:30, to `F:\KigalaBackups`. It
  saves the station database whenever one is on that computer.
- **Audit log:** the online audit log guard below was added.

When a new random value is needed, make it on your own computer so it never appears anywhere else:

```
python -c "import secrets; print(secrets.token_hex(32))"
```

### Online audit log guard (Neon)

**Why the REVOKE is not enough.**
- On Neon, the app's database account (`neondb_owner`) belongs to `neon_superuser`.
- `neon_superuser` holds PostgreSQL's built-in `pg_write_all_data` role.
- That role can update and delete rows in every table, whatever the table's own permissions say.
- So `REVOKE UPDATE, DELETE` alone has no effect there. It does stop `TRUNCATE`.

**The guard.** The live database has a guard (trigger) on both tables. It refuses any edit, delete
or emptying, whoever runs it. Run the same commands in Neon's SQL Editor on any new or rebuilt
online database:

```sql
REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs, audit_seals FROM neondb_owner;

CREATE OR REPLACE FUNCTION audit_is_add_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'The audit log is add-only: % on % is not allowed (security review S-01)', TG_OP, TG_TABLE_NAME
    USING ERRCODE = 'insufficient_privilege';
END
$$;
CREATE TRIGGER audit_logs_add_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs
  FOR EACH STATEMENT EXECUTE FUNCTION audit_is_add_only();
CREATE TRIGGER audit_seals_add_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_seals
  FOR EACH STATEMENT EXECUTE FUNCTION audit_is_add_only();
```

**Check.** This must fail with "The audit log is add-only". It changes nothing:

```sql
UPDATE audit_logs SET reason = reason WHERE id = 0;
```

**Effect on the app.** None: the app only adds and reads audit entries.

**Limit and undo.** The table owner can remove the guard, and that is also how to undo it:

```sql
DROP TRIGGER audit_logs_add_only ON audit_logs;
DROP TRIGGER audit_seals_add_only ON audit_seals;
```

Removing it is a deliberate step, and the fingerprint check would still show entries changed
afterwards.

### Still to do by the owner

- Move the backups off drive F: (USB drive or cloud folder).
- Turn on Device encryption when convenient.
- Practise restoring a backup once a month.

## Review of 25 Oct 2026 (F-01 to F-15)

Findings with a regression test in `tests/test_audit_fixes.py`:

- **F-01:** only `public/` is published as plain files on Vercel. Keep `petrol_station/public/`.
- **F-02:** a temporary password only allows changing it.
- **F-03:** a password cannot be reset without the current one.
- **F-05:** logging out ends the session on the server.
- **F-07:** optional 2-step login for managers and the director.
- **F-09:** made-up usernames behave exactly like real ones.
- **F-10:** someone guessing a password cannot lock the real person out.
- **F-12:** scripts run only from this site and the one chart file.
- **F-13:** the most-guessed passwords are refused.
- **F-14:** salary figures are never kept as offline copies on the phone.
- **F-15:** the session cookie carries no part of the password hash.

Other findings:

- **F-08:** the station server listens only on this computer by default (`HOST`). Phones use the
  HTTPS site (`serve.py`, `start.bat`).
- **F-11:** Pillow 13 or later (`requirements.txt`).
- **F-04, F-06:** their write-ups were not kept in the repository.
