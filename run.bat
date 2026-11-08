@echo off
title AmmySave Video Downloader
echo ========================================================
echo        AmmySave - Social Video Downloader Server
echo ========================================================
echo.

cd /d "%~dp0"

echo [1/3] Checking Python dependencies...
python -m pip install -r requirements.txt --quiet

echo [2/3] Starting Backend & Frontend Server at http://localhost:8000 ...
echo.
echo Website link: http://localhost:8000
echo (Click or open the link in your browser)
echo.

start http://localhost:8000

python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
pause
