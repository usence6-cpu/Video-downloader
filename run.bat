@echo off
title OmniSave Video Downloader
echo ========================================================
echo        OmniSave - Social Video Downloader Server
echo ========================================================
echo.

cd /d "%~dp0"

echo [1/3] Checking Python dependencies...
python -m pip install -r backend\requirements.txt --quiet

echo [2/3] Starting Backend & Frontend Server at http://localhost:8000 ...
echo.
echo Website link: http://localhost:8000
echo (Browser kholne k lye neeche link pr click karein ya copy karein)
echo.

start http://localhost:8000

python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
pause
