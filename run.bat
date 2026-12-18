@echo off
rem Abre OpenSCAD GUI Mejorada. La primera vez instala lo que haga falta.
setlocal
cd /d "%~dp0"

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

%PY% -c "import PySide6, pyqtgraph, OpenGL, numpy" >nul 2>nul
if errorlevel 1 (
  echo Instalando PySide6, pyqtgraph, PyOpenGL y numpy ^(solo la primera vez, necesita internet^)...
  %PY% -m pip --version >nul 2>nul
  if errorlevel 1 %PY% -m ensurepip --upgrade
  %PY% -m pip install -r requirements.txt
  if errorlevel 1 (
    echo No se pudieron instalar las bibliotecas. Revisa la conexion a internet y vuelve a intentarlo.
    pause
    exit /b 1
  )
)

%PY% main.py %*
if errorlevel 1 (
  echo.
  echo El programa termino con un error. El detalle esta en:
  echo   %LOCALAPPDATA%\OpenSCAD-GUI-Mejorada\startup.log
  pause
)
