@echo off
cd /d "%~dp0"
if exist "dist\BatchPrint.exe" (
    start "" "dist\BatchPrint.exe" %*
) else (
    start "" pythonw.exe app.py %*
)
