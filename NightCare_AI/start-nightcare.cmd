@echo off
setlocal
cd /d "%~dp0.."
set "nightcare_py=.venv\Scripts\python.exe"
if not exist "%nightcare_py%" (
  python -m venv .venv
  if errorlevel 1 goto failed
)
"%nightcare_py%" -c "from zoneinfo import ZoneInfo; import flask, holidays, networkx, pyproj, scipy, shapely, waitress; ZoneInfo('Asia/Seoul')" >nul 2>&1
if errorlevel 1 (
  "%nightcare_py%" -m pip install -r NightCare_AI\requirements.txt
  if errorlevel 1 goto failed
)
if /i "%~1"=="--setup" (
  "%nightcare_py%" -B -X utf8 NightCare_AI\backend\configure_keys.py
  exit /b
)
if /i "%~1"=="--local-ai" (
  echo NightCare local AI: http://127.0.0.1:8766/#chat
  echo Press Ctrl+C to stop the server.
  "%nightcare_py%" -B -X utf8 NightCare_AI\backend\server.py --port 8766 --local-ai
) else (
  echo NightCare: http://127.0.0.1:8765/
  echo Press Ctrl+C to stop the server.
  "%nightcare_py%" -B -X utf8 NightCare_AI\backend\server.py
)
if errorlevel 1 goto failed
exit /b 0
:failed
echo NightCare stopped. Check the message above before reopening.
pause
exit /b 1
