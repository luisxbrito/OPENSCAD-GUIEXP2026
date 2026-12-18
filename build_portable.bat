@echo off
rem Compila OpenSCAD GUI Mejorada como ejecutable portable (dist\OpenSCAD_GUI_Mejorada.exe).
rem build_portable.py instala lo que falte, actualiza PyInstaller y prueba el ejecutable al final.
setlocal
cd /d "%~dp0"
echo ===================================================
echo  Iniciando compilacion portable...
echo ===================================================

rem Python: el lanzador "py" si esta y, si no, "python". Se prueba ejecutandolo: el alias de la
rem Microsoft Store aparece en "where python" pero no ejecuta nada.
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY (
  python -c "import sys" >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo No se encontro Python.
  echo Instala Python 3.10 o mas nuevo desde https://www.python.org/downloads/
  echo marcando "Add python.exe to PATH", y vuelve a abrir este archivo.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  %PY% -c "import sys; print('Hace falta Python 3.10 o mas nuevo; este es el %%d.%%d.' %% sys.version_info[:2])"
  echo Instala una version nueva desde https://www.python.org/downloads/ y vuelve a abrir este archivo.
  pause
  exit /b 1
)

%PY% build_portable.py %*
if errorlevel 1 (
  echo.
  echo La compilacion fallo: el motivo esta en los mensajes de arriba.
)
pause
