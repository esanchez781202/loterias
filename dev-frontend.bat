@echo off
cd /d "%~dp0\frontend"

echo.
echo Iniciando servidor de desarrollo Astro (hot reload)...
echo Asegurate de que la API de Docker este corriendo en http://localhost:8000
echo.
echo Si es la primera vez, instala dependencias:
echo   npm install
echo.
echo Abre http://localhost:4321 para ver el frontend en modo dev.
echo Ctrl+C para parar.
echo.

where npm >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: npm no encontrado. Instala Node.js desde https://nodejs.org/
    pause
    exit /b 1
)

if not exist node_modules (
    echo Instalando dependencias npm...
    npm install
)

npm run dev
