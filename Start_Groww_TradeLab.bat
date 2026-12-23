@echo off
cd /d "%~dp0"
if exist "C:\Users\Admin\AppData\Local\Programs\Python\Python314\pythonw.exe" (
    start "" "C:\Users\Admin\AppData\Local\Programs\Python\Python314\pythonw.exe" "%~dp0launch_tradelab.pyw"
) else (
    start "" pyw "%~dp0launch_tradelab.pyw"
)
exit /b 0
