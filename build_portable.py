"""Script automatizado para compilar OpenSCAD GUI Mejorada como ejecutable portable.

Uso:
    python build_portable.py            # dist/OpenSCAD_GUI_Mejorada.exe + ZIP con los ejemplos
    python build_portable.py --no-zip   # solo el .exe
    python build_portable.py --debug    # dist/OpenSCAD_GUI_Mejorada_debug.exe, con consola

Después de compilar se arranca el ejecutable con --self-test: si no llega a abrir la ventana, la
compilación falla y se muestra el registro de arranque, en vez de repartir un .exe que no abre.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile


def self_test(exe_path: str) -> bool:
    """Arranca el ejecutable con --self-test (sin mostrar la ventana) y mira que salga bien."""
    log_path = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "OpenSCAD-GUI-Mejorada",
                            "startup.log")
    print("Probando el ejecutable (--self-test)…")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    try:
        run = subprocess.run([exe_path, "--self-test"], env=env, timeout=180)
        code = run.returncode
    except subprocess.TimeoutExpired:
        code = None
    log = ""
    if os.path.isfile(log_path):
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            log = fh.read()
    if code == 0 and "Ventana abierta" in log:
        print("  OK: la ventana se abre.")
        return True
    print(f"ERROR: el ejecutable no arrancó (código {code}). Registro de arranque ({log_path}):")
    print(log or "  (vacío: el proceso murió antes de escribir nada)")
    return False


def build(create_zip: bool = True, debug: bool = False) -> int:
    root = os.path.abspath(os.path.dirname(__file__))
    os.chdir(root)

    print("==================================================================")
    print(" Compilando OpenSCAD GUI Mejorada como Ejecutable Portable")
    print("==================================================================")
    print(f"Directorio base: {root}")
    print(f"Python: {sys.executable} ({sys.version.split()[0]})")

    # Asegurar que PyInstaller esté instalado
    try:
        import PyInstaller
        print(f"PyInstaller detectado: versión {PyInstaller.__version__}")
    except ImportError:
        print("ERROR: PyInstaller no está instalado. Ejecute: pip install pyinstaller")
        return 1

    # Asegurar que resources/icon.ico existe
    icon_src = os.path.join(root, "..", "resources", "icons", "openscad.ico")
    icon_dst = os.path.join(root, "resources", "icon.ico")
    if not os.path.isfile(icon_dst) and os.path.isfile(icon_src):
        os.makedirs(os.path.join(root, "resources"), exist_ok=True)
        shutil.copy(icon_src, icon_dst)
        print(f"Icono copiado a: {icon_dst}")

    dist_dir = os.path.join(root, "dist")

    spec_file = os.path.join(root, "OpenSCAD_GUI_Mejorada.spec")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        spec_file,
    ]

    print(f"Ejecutando: {' '.join(cmd)}")
    env = dict(os.environ, SCADGUI_CONSOLE="1" if debug else "0")
    result = subprocess.run(cmd, env=env)
    if result.returncode != 0:
        print("ERROR durante la compilación con PyInstaller.")
        return result.returncode

    exe_path = os.path.join(dist_dir, "OpenSCAD_GUI_Mejorada_debug.exe" if debug else "OpenSCAD_GUI_Mejorada.exe")
    if not os.path.isfile(exe_path):
        print(f"ERROR: No se encontró el ejecutable en {exe_path}")
        return 1

    exe_size_mb = os.path.getsize(exe_path) / (1024 * 1024)
    print("------------------------------------------------------------------")
    print("Ejecutable generado:")
    print(f"  Ruta:   {exe_path}")
    print(f"  Tamaño: {exe_size_mb:.2f} MB")
    if not self_test(exe_path):
        return 1

    if create_zip and not debug:
        zip_path = os.path.join(dist_dir, "OpenSCAD_GUI_Mejorada_Portable.zip")
        print(f"Empaquetando en ZIP portable: {zip_path}")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(exe_path, "OpenSCAD_GUI_Mejorada.exe")
            # Incluir carpeta de ejemplos para acceso rápido si se descomprime
            examples_dir = os.path.join(root, "examples")
            if os.path.isdir(examples_dir):
                for f in os.listdir(examples_dir):
                    if f.endswith(".scad"):
                        zf.write(os.path.join(examples_dir, f), f"ejemplos/{f}")
        zip_size_mb = os.path.getsize(zip_path) / (1024 * 1024)
        print(f"  Archivo ZIP: {zip_path} ({zip_size_mb:.2f} MB)")

    print("==================================================================")
    print(" Distribución portable lista para usar en cualquier PC con Windows")
    print("==================================================================")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compilar OpenSCAD GUI portable")
    parser.add_argument("--no-zip", action="store_true", help="No crear archivo .zip")
    parser.add_argument("--debug", action="store_true", help="Ejecutable con consola, para ver los errores")
    args = parser.parse_args()

    sys.exit(build(create_zip=not args.no_zip, debug=args.debug))
