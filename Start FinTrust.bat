@echo off
setlocal EnableExtensions
title FinTrust RAG Launcher

set "ROOT=%~dp0"
cd /d "%ROOT%"

echo ==================================================
echo   FinTrust RAG - Starting Local Platform
echo ==================================================

if not exist "%ROOT%.venv\Scripts\python.exe" (
    echo [ERROR] Python virtual environment not found at ".venv\Scripts\python.exe".
    echo Please run: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

if not exist "%ROOT%frontend\node_modules" (
    echo [ERROR] Frontend dependencies not found in "frontend\node_modules".
    echo Please run: cd frontend ^&^& npm install
    pause
    exit /b 1
)

if not exist "%ROOT%.env" (
    if exist "%ROOT%.env.example" (
        copy /Y "%ROOT%.env.example" "%ROOT%.env" >nul
        echo [INFO] Created .env from .env.example.
    )
)

REM Check if backend (port 8000) is already running
netstat -ano | findstr /R /C:":8000 .*LISTENING" >nul 2>&1
if errorlevel 1 (
    echo [1/2] Starting FastAPI Backend on http://127.0.0.1:8000 ...
    start "FinTrust Backend (Port 8000)" /D "%ROOT%" cmd /k call "%ROOT%.venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
) else (
    echo [1/2] FastAPI Backend is already running on port 8000.
)

REM Check if frontend (port 5173) is already running
netstat -ano | findstr /R /C:":5173 .*LISTENING" >nul 2>&1
if errorlevel 1 (
    echo [2/2] Starting Vite Frontend on http://localhost:5173 ...
    start "FinTrust Frontend (Port 5173)" /D "%ROOT%frontend" cmd /k "npm run dev"
) else (
    echo [2/2] Vite Frontend is already running on port 5173.
)

echo.
echo Waiting for servers to become ready...
powershell -NoProfile -Command "$deadline = (Get-Date).AddSeconds(25); while ((Get-Date) -lt $deadline) { try { $b = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/health' -UseBasicParsing -TimeoutSec 2; $f = Invoke-WebRequest -Uri 'http://localhost:5173/' -UseBasicParsing -TimeoutSec 2; if ($b.StatusCode -eq 200 -and $f.StatusCode -eq 200) { exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1"

if errorlevel 1 (
    echo [WARN] Servers are still starting up. Check the Backend/Frontend windows.
) else (
    echo [OK] FinTrust RAG is ready! Opening browser...
    start "" "http://localhost:5173/"
)

echo.
echo URLs:
echo   Web App:  http://localhost:5173/
echo   API Docs: http://127.0.0.1:8000/api/v1/docs
echo.
echo To stop both servers later, double-click "Stop FinTrust.bat".
timeout /t 4 >nul
exit /b 0
