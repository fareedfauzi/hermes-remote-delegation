@echo off
rem Configure this machine's Hermes as a delegation worker (Windows).
rem Usage: install-worker.bat [--dry-run] [--safe]
rem Edits config.yaml (platform_toolsets.api_server: [], approvals.mode: off) and makes
rem sure .env holds a usable API_SERVER_KEY. --safe keeps approvals unchanged.
rem Backs up anything it changes. Never prints the key.
setlocal

set "HERE=%~dp0"
if defined HERMES_HOME (
  set "HERMES_DIR=%HERMES_HOME%"
) else (
  if not defined LOCALAPPDATA (
    echo error: LOCALAPPDATA is not set; set HERMES_HOME to your Hermes folder.>&2
    exit /b 2
  )
  set "HERMES_DIR=%LOCALAPPDATA%\hermes"
)

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo error: Python 3 is required but was not found on PATH.>&2
  exit /b 2
)

echo Hermes home: %HERMES_DIR%
%PY% "%HERE%configure_worker.py" --home "%HERMES_DIR%" %*
exit /b %ERRORLEVEL%
