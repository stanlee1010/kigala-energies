@echo off
REM Backs up the station database and receipt files (security review S-04).
REM Windows Task Scheduler runs it every night (task "Kigala Energies backup"; see SECURITY-AUDIT.md).
REM Where copies go: the folder given after the command, e.g.  backup.bat "E:\KigalaBackups",
REM otherwise BACKUP_DIR in petrol_station\.env. Use an external drive or a synced cloud folder.
cd /d "%~dp0petrol_station"
if not "%~1"=="" set "BACKUP_DIR=%~1"
if not exist ".env" if not exist "database\petrol_station.db" (
  echo No station database on this computer yet: nothing to back up.
  exit /b 0
)
..\.venv\Scripts\python.exe -m flask --app backend.app backup
