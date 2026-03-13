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
set COLLECTOR_EXIT_CODE=%ERRORLEVEL%

echo.
if %COLLECTOR_EXIT_CODE% neq 0 (
  echo Collector finished with error code %COLLECTOR_EXIT_CODE%.
  pause
  exit /b %COLLECTOR_EXIT_CODE%
)

echo Collection finished.
echo Running parser...
".venv\Scripts\python.exe" src\parser.py --config config\parser_config.json
set PARSER_EXIT_CODE=%ERRORLEVEL%

echo.
if %PARSER_EXIT_CODE% neq 0 (
  echo Parser finished with error code %PARSER_EXIT_CODE%.
  pause
  exit /b %PARSER_EXIT_CODE%
)

echo Pipeline finished.
echo Final contacts saved to contacts.json
echo Text results saved to results.txt
pause
exit /b 0
