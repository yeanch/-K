@echo off
setlocal
title Naked-K v2.1 PWA + TradingView Screener
cd /d "%~dp0"

echo ========================================================
echo   Naked-K v2.1 PWA + TradingView Screener Server
echo ========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found. Please install Python 3.10+ and check Add Python to PATH.
    pause
    exit /b 1
)

echo [1/2] Checking Python packages...
python -c "import fastapi, uvicorn, requests, yfinance, pandas" >nul 2>nul
if errorlevel 1 (
    echo Installing requirements.txt ...
    pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] pip install failed.
        pause
        exit /b 1
    )
) else (
    echo Packages OK.
)

echo.
echo [2/2] Starting server at http://127.0.0.1:8000 ...
echo Browser will open automatically once ready.
echo Keep this window open while using the app. Close it to stop.
echo.

python server.py --open-browser
echo.
echo Server stopped.
pause
