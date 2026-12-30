@echo off
rem Windows version of the Makefile. Example: .\make chaos-rename
setlocal
cd /d "%~dp0"
set CLI=docker compose exec -T aegis-api python -m aegis.cli
set PY=%USERPROFILE%\.venvs\aegisdq\Scripts\python.exe
set T=%~1
if "%T%"=="up" (docker compose up -d --build --wait --remove-orphans minio postgres aegis-api dagster-webserver && docker compose up -d --remove-orphans & goto :end)
if "%T%"=="down" (docker compose stop & goto :end)
if "%T%"=="run" (%CLI% run & goto :end)
if "%T%"=="status" (%CLI% status & goto :end)
if "%T%"=="reset" (%CLI% reset & goto :end)
if "%T%"=="demo" (%CLI% demo rename & goto :end)
if "%T%"=="test" ("%PY%" -m pytest -n 4 & goto :end)
if "%T:~0,6%"=="chaos-" (%CLI% chaos %T:~6% & goto :end)
echo Use: up, down, run, status, reset, demo, test, chaos-rename, chaos-type, chaos-nulls, chaos-duplicates
exit /b 1
:end
exit /b %ERRORLEVEL%
