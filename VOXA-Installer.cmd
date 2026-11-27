@echo off
rem VOXA installer: double-click to install or update VOXA for the logged-on user.
rem Runs Windows PowerShell 5.1 with the execution policy bypassed for this process only.
rem Arguments are passed on, e.g. VOXA-Installer.cmd -DryRun, -Check or -Uninstall.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\installer\voxa-installer.ps1" %*
set VOXA_EXIT=%ERRORLEVEL%
echo.
pause
exit /b %VOXA_EXIT%
