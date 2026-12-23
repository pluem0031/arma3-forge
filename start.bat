@echo off
title Arma Forge
cd /d "%~dp0"
rem The addresses to open and (on first run) the one-time setup code are printed below.
rem Console-only fallback for the owner login: setup-password.bat
if not defined PYTHON (
  for /f "delims=" %%p in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYTHON=%%p"
)
if not defined PYTHON set "PYTHON=python"
rem Exit code 3 = Arma Forge updated itself and asks to be started again.
:run
"%PYTHON%" -m armaforge
if %errorlevel%==3 goto run
pause
