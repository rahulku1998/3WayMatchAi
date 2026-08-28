@echo off
REM Manual run of the DPR submission. Pass --submit to actually post.
REM   run_dpr.cmd              -> dry run
REM   run_dpr.cmd --submit     -> posts to SAP

setlocal
cd /d "%~dp0.."

if "%~1"=="" (
    python -m sap_dpr_agent submit --config config\config.yaml --dry-run
) else (
    python -m sap_dpr_agent submit --config config\config.yaml %*
)

echo.
echo Exit code: %ERRORLEVEL%
endlocal
