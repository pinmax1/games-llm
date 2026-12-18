@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "launcher=python"
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto run
set "launcher=py -3"
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto run
echo Python 3.10 or later is required. Install Python and add it to PATH.
pause
exit /b 1
:run
%launcher% -B -X utf8 run_qwen.py %*
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
