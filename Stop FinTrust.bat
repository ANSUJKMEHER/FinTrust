@echo off
setlocal EnableExtensions
title Stop FinTrust RAG

echo Stopping FinTrust RAG servers on ports 8000 and 5173...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8000,5173 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { try { Stop-Process -Id $_ -Force -ErrorAction Stop; Write-Host ('Stopped PID ' + $_) } catch {} }"
echo Done.
timeout /t 2 >nul
exit /b 0
