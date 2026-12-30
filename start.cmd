@echo off
setlocal
set "VENV_PY=%LOCALAPPDATA%\GameCraft\venv\Scripts\pythonw.exe"
if not exist "%VENV_PY%" set "VENV_PY=%LOCALAPPDATA%\GameAgentStudio\venv\Scripts\pythonw.exe"
if not exist "%VENV_PY%" (
  echo [ERROR] Python venv not found at %VENV_PY%
  pause
  exit /b 1
)
set "ENTRY=%~dp0gamecraft_entry.py"
if exist "%ENTRY%" (
  start "" "%VENV_PY%" "%ENTRY%" %*
) else (
  start "" "%VENV_PY%" -m gas.desktop %*
)
