@echo off
setlocal
cd /d "%~dp0"
title Configurar Sorcerer Intelligence

echo ==========================================
echo   CONFIGURAR SORCERER INTELLIGENCE
echo ==========================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m venv .venv
) else (
  python -m venv .venv
)
if errorlevel 1 (
  echo ERROR: Instala Python 3.11 o superior desde python.org.
  echo Durante la instalacion marca "Add Python to PATH".
  pause
  exit /b 1
)

call .venv\Scripts\activate.bat
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)"
if errorlevel 1 (
  echo ERROR: Necesitas Python 3.11 o superior.
  pause
  exit /b 1
)
python -m pip install --upgrade pip
if errorlevel 1 goto :error
python -m pip install -e ".[dev]"
if errorlevel 1 goto :error

if not exist ".env" (
  copy ".env.example" ".env" >nul
  if errorlevel 1 goto :error
  echo Se ha creado backend\.env a partir de .env.example.
) else (
  echo Ya existe .env; no se ha sobrescrito.
)

echo.
echo Se abrira Notepad. Rellena SOLO estos tres campos:
echo   DISCORD_TOKEN
echo   SUPABASE_URL
echo   SUPABASE_SERVICE_ROLE_KEY
echo.
echo Guarda el archivo y cierra Notepad. No compartas esas claves.
notepad ".env"
echo.
echo Configuracion preparada. Ahora puedes ejecutar INICIAR_BOT.bat.
pause
exit /b 0

:error
echo.
echo ERROR durante la instalacion. Revisa que Python 3.11+ este instalado.
pause
exit /b 1
