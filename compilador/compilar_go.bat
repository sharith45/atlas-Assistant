@echo off
chcp 65001 >nul
title Compilador Servidor WhatsApp Go
echo ======================================================================
echo   COMPILANDO SERVIDOR DE WHATSAPP (GO)
echo ======================================================================
echo.
cd /d "%~dp0\..\modulos\whatsapp\servidor"
echo Ejecutando: go build -o whatsapp.exe ./whatsapp
go build -o whatsapp.exe ./whatsapp
if %errorlevel% equ 0 (
    echo.
    echo ✅ Servidor Go compilado con éxito: modulos\whatsapp\servidor\whatsapp.exe
    if exist "..\..\..\dist\Atlas" (
        copy /y "whatsapp.exe" "..\..\..\dist\Atlas\modulos\whatsapp\servidor\whatsapp.exe" >nul
        if exist "..\..\..\dist\Atlas\_internal" (
            copy /y "whatsapp.exe" "..\..\..\dist\Atlas\_internal\modulos\whatsapp\servidor\whatsapp.exe" >nul
        )
        echo ✅ Copiado a dist\Atlas\ y dist\Atlas\_internal\
    )
) else (
    echo.
    echo ❌ Error compilando whatsapp.exe en Go.
)
echo.
pause
