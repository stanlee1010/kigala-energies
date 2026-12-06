@echo off
REM Double-click to start the Kigala Energies station system.
REM This computer only (plain HTTP). Phones use the HTTPS internet site (security audit F-08).
cd /d "%~dp0petrol_station"
if not exist "..\.venv\Scripts\python.exe" (
  echo Creating Python environment...
  py -3.12 -m venv ..\.venv || python -m venv ..\.venv
  ..\.venv\Scripts\python.exe -m pip install -r requirements.txt
)
REM The training portal (practice data, separate database) opens in its own window on port 8001.
start "Training portal (practice)" cmd /c "%~dp0start-training.bat"
echo.
echo  REAL station system:   http://localhost:8000
echo  Training portal:       http://localhost:8001  (practice only)
echo  Phones and other computers: use the station's HTTPS internet site.
echo.
REM Open the website in the default browser a few seconds after the server starts.
start "" cmd /c "timeout /t 5 >nul & start http://localhost:8000"
..\.venv\Scripts\python.exe serve.py
pause
