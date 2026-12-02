@echo off
cd /d "%~dp0"
if not exist logs mkdir logs
"C:\Python314\python.exe" train.py >> logs\train.log 2>&1
exit /b %ERRORLEVEL%
