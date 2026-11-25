@echo off
setlocal
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo mc environment not found. Run .\install.ps1 first. >&2
    exit /b 1
)
set "MC_HOME=%ROOT%"
set "PYTHONPATH=%ROOT%"
"%PY%" -m mcctl %*
