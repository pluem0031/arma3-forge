@echo off
rem Started by the "Arma Forge" scheduled task at boot (no console, no logon needed).
rem Restarts Arma Forge 10 seconds after it stops. Output goes to data\service.log.
rem Python: set PYTHON to a full python.exe path to pick one; otherwise the newest Python 3 from the
rem py launcher is used, then python on PATH.
cd /d "%~dp0"
if not exist "data" mkdir "data"
if not defined PYTHON (
  for /f "delims=" %%p in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYTHON=%%p"
)
if not defined PYTHON set "PYTHON=python"
:loop
echo [%date% %time%] starting Arma Forge (%PYTHON%) >> "data\service.log"
"%PYTHON%" -m fasterweb >> "data\service.log" 2>&1
echo [%date% %time%] Arma Forge exited with code %errorlevel%, restarting in 10 s >> "data\service.log"
ping -n 11 127.0.0.1 >nul
goto loop
