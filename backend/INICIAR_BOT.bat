@echo off
setlocal
cd /d "%~dp0"
title Sorcerer Intelligence Bot

echo ==========================================
echo   SORCERER INTELLIGENCE - BOT
echo ==========================================
echo.

if not exist ".venv\Scripts\python.exe" (
  echo Primero ejecuta CONFIGURAR_BOT.bat.
  pause
  exit /b 1
)
if not exist ".env" (
  echo Falta backend\.env. Ejecuta CONFIGURAR_BOT.bat.
  pause
  exit /b 1
)

call .venv\Scripts\activate.bat
python -m discord_adapter --check
if errorlevel 1 (
  echo.
  echo Revisa los campos indicados en el archivo .env.
  pause
  exit /b 1
)

echo Iniciando bot. Deja esta ventana abierta.
echo Para detenerlo, pulsa Ctrl+C.
echo.
python -m discord_adapter
if errorlevel 1 (
  echo.
  echo El bot se ha detenido por un error. Lee el mensaje anterior.
)
pause
