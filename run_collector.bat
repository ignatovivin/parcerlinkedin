@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Python venv not found: .venv\Scripts\python.exe
  pause
  exit /b 1
)

echo Running collector...
".venv\Scripts\python.exe" src\collector.py --config config\collector_config.json
set EXIT_CODE=%ERRORLEVEL%

echo.
if %EXIT_CODE% neq 0 (
  echo Collector finished with error code %EXIT_CODE%.
) else (
  echo Collection finished.
  echo Final contacts saved to contacts.json
)
pause
exit /b %EXIT_CODE%
