@echo off
cd /d "%~dp0"

echo.
echo [1/5] Reconstruyendo frontend Astro (puede tardar ~2 min la primera vez)...
docker-compose build --no-cache web
docker-compose up -d --no-deps web

echo.
echo [2/5] Reconstruyendo contenedor API...
docker-compose up -d --build --no-deps api
if %errorlevel% neq 0 (
    echo ERROR al construir la API.
    pause
    exit /b 1
)

echo.
echo [3/5] Iniciando Keycloak (primera vez puede tardar 60-90 segundos)...
docker-compose up -d --no-deps keycloak

echo.
echo [4/5] Esperando que la API arranque...
:wait
ping 127.0.0.1 -n 4 >nul
docker inspect --format "{{.State.Status}}" loterias_api 2>nul | findstr "running" >nul
if %errorlevel% neq 0 goto wait
ping 127.0.0.1 -n 5 >nul

echo.
echo [5/5] Cargando datos sinteticos si la BD esta vacia...
docker exec loterias_api python seed_data.py
echo.

echo ══════════════════════════════════════════════════════
echo  Servicios disponibles:
echo    Analizador:  http://localhost:8080
echo    API:         http://localhost:8000/docs
echo    Keycloak:    http://localhost:8180
echo      Admin:     admin / admin123
echo      Realm:     loterias
echo      Usuario:   demo / Demo1234!
echo ══════════════════════════════════════════════════════
echo.
echo Nota: Keycloak puede tardar 60-90 segundos en estar listo.
echo Si al entrar en Mi Apuesta o Predicciones ves error de auth,
echo espera un momento y recarga la pagina.
echo.
echo Logs en tiempo real (Ctrl+C para salir):
echo.
docker-compose logs -f api web keycloak
