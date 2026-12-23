@echo off
setlocal
cd /d "%~dp0"
if exist "data\server.pid" (
    set /p PID=<data\server.pid
    echo Stopping Groww TradeLab server PID %PID%...
    taskkill /PID %PID% /F /T >nul 2>&1
    del /q "data\server.pid" >nul 2>&1
    echo Stopped.
) else (
    echo No server.pid found. Checking port 8765...
    for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8765 ^| findstr LISTENING') do (
        taskkill /PID %%a /F >nul 2>&1
        echo Stopped PID %%a.
    )
)
pause
