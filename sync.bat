@echo off
setlocal
if "%~1"=="/?" goto help
if /I "%~1"=="-help" goto help
if /I "%~1"=="--help" goto help
where pwsh >nul 2>nul
if %ERRORLEVEL% equ 0 (
    pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync.ps1" %*
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync.ps1" %*
)
exit /b %ERRORLEVEL%

:help
where pwsh >nul 2>nul
if %ERRORLEVEL% equ 0 (
    pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync.ps1" -Help
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync.ps1" -Help
)
exit /b %ERRORLEVEL%
