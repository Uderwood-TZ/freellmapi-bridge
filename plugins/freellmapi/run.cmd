@echo off
setlocal
set "BUNDLED_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%BUNDLED_PYTHON%" goto bundled
where py.exe >nul 2>&1
if not errorlevel 1 goto launcher
python.exe -B -X utf8 "%~dp0server.py"
exit /b %errorlevel%
:launcher
py -3 -B -X utf8 "%~dp0server.py"
exit /b %errorlevel%
:bundled
"%BUNDLED_PYTHON%" -B -X utf8 "%~dp0server.py"
exit /b %errorlevel%
