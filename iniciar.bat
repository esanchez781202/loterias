@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo.
echo  Analizador de Loterias Espanolas
echo  ==================================
echo.

echo [1/3] Verificando Docker...
docker info >nul 2>&1
if %errorlevel% neq 0 (
    echo  ERROR: Docker Desktop no esta corriendo.
    echo  Abre Docker Desktop y vuelve a intentarlo.
    pause
    exit /b 1
)
echo  OK - Docker disponible

echo.
echo [2/3] Construyendo e iniciando contenedores...
echo  (La primera vez puede tardar varios minutos descargando imagenes)
echo.
docker-compose up -d --build
if %errorlevel% neq 0 (
    echo.
    echo  ERROR al iniciar los contenedores.
    echo  Revisa los mensajes de error arriba.
    pause
    exit /b 1
)
echo.
echo  OK - Contenedores iniciados

echo.
echo [3/3] Esperando que los servicios arranquen...
set /a INTENTOS=0
:wait_loop
set /a INTENTOS+=1
if %INTENTOS% gtr 40 (
    echo  AVISO: timeout esperando la API. Comprueba con: docker-compose logs api
    goto open_browser
)
ping 127.0.0.1 -n 4 >nul
docker inspect --format "{{.State.Status}}" loterias_api 2>nul | findstr "running" >nul
if %errorlevel% neq 0 goto wait_loop
ping 127.0.0.1 -n 6 >nul
echo  OK - Servicios en marcha

:open_browser
echo.
echo  ==========================================
echo   SISTEMA LISTO
echo.
echo   Analizador : http://localhost:8080
echo   API REST   : http://localhost:8000
echo  ==========================================
echo.

start "" http://localhost:8080

echo Pulsa cualquier tecla para ver los logs en tiempo real...
echo (Ctrl+C para salir de los logs sin detener el sistema)
pause >nul
docker-compose logs -f
