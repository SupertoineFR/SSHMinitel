@echo off
rem Start the Minitel gateway. Arguments are passed on, e.g.  start.bat -Record
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*
if errorlevel 1 pause
