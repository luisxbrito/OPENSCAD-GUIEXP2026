"""OpenSCAD GUI Mejorada — punto de entrada.

Uso:
    python main.py                 abre el programa con un modelo vacío
    python main.py pieza.scad      abre un archivo
    python main.py --self-test     arranca, comprueba que la ventana se crea y sale (código 0 si va bien)

El ejecutable de Windows no tiene consola: si algo falla al arrancar, el error se escribe en
%LOCALAPPDATA%\\OpenSCAD-GUI-Mejorada\\startup.log (también los cierres de bibliotecas nativas,
como un controlador de OpenGL) y se muestra en un mensaje.
"""

import faulthandler
import os
import sys
import time
import traceback

# Silenciar avisos no críticos del parser de perfiles ICC de monitores en Qt
rules = os.environ.get("QT_LOGGING_RULES", "")
if "qt.gui.icc" not in rules:
    os.environ["QT_LOGGING_RULES"] = (rules + ";qt.gui.icc=false").strip(";")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SELF_TEST = "--self-test"


def log_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "OpenSCAD-GUI-Mejorada")


LOG_PATH = os.path.join(log_dir(), "startup.log")


class StartupLog:
    """Registro del arranque. faulthandler escribe aquí también si el proceso muere en código
    nativo (sin excepción de Python), que es lo que pasa con un controlador de OpenGL roto."""

    def __init__(self, path: str):
        self.path = path
        self.t0 = time.monotonic()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self.fh = open(path, "w", encoding="utf-8", buffering=1)
        except OSError:                     # sin carpeta donde escribir: se sigue sin registro
            self.fh = None
        if self.fh is not None:
            faulthandler.enable(self.fh)

    def write(self, text: str) -> None:
        if self.fh is not None:
            self.fh.write(f"[{time.monotonic() - self.t0:7.2f}s] {text}\n")


def native_message(title: str, text: str) -> None:
    """Mensaje que se ve aunque Qt no haya podido cargar (en Windows, con la API del sistema)."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
            return
        except (OSError, AttributeError):
            pass
    print(f"{title}\n{text}", file=sys.stderr)


MIN_PYTHON = (3, 10)


def main() -> int:
    log = StartupLog(LOG_PATH)
    log.write(f"Python {sys.version.split()[0]} · frozen={getattr(sys, 'frozen', False)} · {sys.executable}")
    if sys.version_info < MIN_PYTHON:
        log.write("Python demasiado viejo")
        native_message("OpenSCAD GUI Mejorada",
                       f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required / Hace falta Python "
                       f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]} o más nuevo (este es el {sys.version.split()[0]}).\n\n"
                       "https://www.python.org/downloads/")
        return 1
    self_test = SELF_TEST in sys.argv[1:]
    args = [a for a in sys.argv[1:] if a != SELF_TEST]
    try:
        from PySide6 import __version__ as pyside_version
        from PySide6.QtCore import QLoggingCategory, QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError as exc:
        log.write("Falta PySide6:\n" + traceback.format_exc())
        native_message("OpenSCAD GUI Mejorada",
                       f"PySide6 could not be loaded / No se pudo cargar PySide6:\n{exc}\n\n"
                       f"python -m pip install -r requirements.txt\n\nLog: {LOG_PATH}")
        return 1
    log.write(f"PySide6 {pyside_version}")

    QLoggingCategory.setFilterRules("qt.gui.icc=false")
    app = QApplication(sys.argv[:1] + args)
    app.setApplicationName("OpenSCAD GUI Mejorada")
    app.setOrganizationName("OpenSCAD-GUI-Mejorada")

    from scadgui.i18n import tr

    def show_error(kind, value, tb) -> None:
        """Ninguna excepción se pierde en silencio: va al registro y a un mensaje."""
        text = "".join(traceback.format_exception(kind, value, tb))
        log.write("Excepción:\n" + text)
        if self_test:
            return
        QMessageBox.critical(None, "OpenSCAD GUI Mejorada",
                             tr("Ha fallado algo inesperado:\n{error}\n\nEl detalle está en:\n{path}").format(
                                 error=f"{kind.__name__}: {value}", path=LOG_PATH))
    sys.excepthook = show_error

    try:
        from scadgui.ui.mainwindow import MainWindow
        path = args[0] if args else ""
        win = MainWindow(path)
        win.show()
    except Exception as exc:  # noqa: BLE001 - el arranque no puede fallar sin decir por qué
        log.write("No se pudo abrir la ventana:\n" + traceback.format_exc())
        native_message("OpenSCAD GUI Mejorada",
                       tr("No se pudo abrir la ventana:\n{error}\n\nEl detalle está en:\n{path}").format(
                           error=f"{type(exc).__name__}: {exc}", path=LOG_PATH))
        return 1
    viewer = "OpenGL" if getattr(win, "gl", False) else "imágenes"
    log.write(f"Ventana abierta · visor: {viewer} · {getattr(win, '_gl_error', '') or 'sin errores de OpenGL'}")
    if self_test:
        # Unos segundos de bucle de eventos: así también se pinta (y se inicializa OpenGL).
        QTimer.singleShot(3000, app.quit)
    code = app.exec()
    log.write(f"Salida normal (código {code})")
    if self_test:
        print(f"self-test OK · visor: {viewer} · log: {LOG_PATH}")
    return code


if __name__ == "__main__":
    sys.exit(main())
