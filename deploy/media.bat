@echo off
setlocal
set "ROOT=%~dp0.."
set "ACTION=%~1"
if "%ACTION%"=="" set "ACTION=start"
python "%ROOT%\tools\video_runtime.py" %ACTION%
set "CODE=%ERRORLEVEL%"
if "%CODE%"=="0" if not "%ACTION%"=="status" echo Logs: "%ROOT%\deploy\logs"
exit /b %CODE%
