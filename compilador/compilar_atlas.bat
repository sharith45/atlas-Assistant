@echo off
chcp 65001 >nul
title Compilador de Atlas System (Go + Python)
echo ======================================================================
echo   COMPILADOR DE ATLAS SYSTEM (Python + Go)
echo ======================================================================
echo.
cd /d "%~dp0\.."
python compilador\compilar.py
echo.
pause
