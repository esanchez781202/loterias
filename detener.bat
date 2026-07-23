@echo off
cd /d "%~dp0"
echo Deteniendo contenedores...
docker-compose down
echo.
echo Contenedores detenidos. Los datos de la BD se conservan.
echo Para borrar tambien los datos: docker-compose down -v
echo.
pause
