"""
setup.py — Crea acceso directo al escritorio para Steam Recommender.

Uso:
    python setup.py
"""

import os
import sys
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()


# ─── Windows ──────────────────────────────────────────────────────────────────

def setup_windows():
    # Buscar pythonw.exe junto al python actual
    python_exe = Path(sys.executable)
    pythonw    = python_exe.parent / "pythonw.exe"
    if not pythonw.exists():
        # py launcher
        pythonw = Path("pythonw.exe")  # esperar que esté en PATH

    # Crear run.bat
    bat_path = BASE_DIR / "run.bat"
    bat_path.write_text(
        f'@echo off\r\n'
        f'cd /d "{BASE_DIR}"\r\n'
        f'"{pythonw}" main.py\r\n',
        encoding="utf-8",
    )
    print(f"Creado: {bat_path}")

    # Convertir icon.png → icon.ico si existe Pillow
    icon_ico = BASE_DIR / "assets" / "icon.ico"
    icon_png = BASE_DIR / "assets" / "icon.png"
    if icon_png.exists() and not icon_ico.exists():
        try:
            from PIL import Image
            img = Image.open(icon_png)
            img.save(icon_ico, format="ICO", sizes=[(256, 256), (48, 48), (32, 32), (16, 16)])
            print(f"Ícono .ico generado: {icon_ico}")
        except Exception as e:
            print(f"No se pudo convertir ícono: {e}")

    # Crear acceso directo .lnk vía PowerShell
    desktop       = Path.home() / "Desktop"
    shortcut_path = desktop / "Steam Recommender.lnk"
    icon_arg      = str(icon_ico) if icon_ico.exists() else ""

    ps = f"""
$ws = New-Object -ComObject WScript.Shell
$s  = $ws.CreateShortcut('{shortcut_path}')
$s.TargetPath       = '{bat_path}'
$s.WorkingDirectory = '{BASE_DIR}'
$s.Description      = 'Steam Recommender'
{f"$s.IconLocation = '{icon_arg}'" if icon_arg else ""}
$s.Save()
"""
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True, text=True
    )
    if result.returncode == 0:
        print(f"Acceso directo creado: {shortcut_path}")
    else:
        print(f"Error al crear acceso directo:\n{result.stderr}")


# ─── macOS ────────────────────────────────────────────────────────────────────

def setup_macos():
    app_path = Path.home() / "Desktop" / "Steam Recommender.app"
    contents = app_path / "Contents" / "MacOS"
    contents.mkdir(parents=True, exist_ok=True)

    launcher = contents / "SteamRecommender"
    launcher.write_text(
        f'#!/bin/bash\ncd "{BASE_DIR}"\n"{sys.executable}" main.py\n'
    )
    launcher.chmod(0o755)

    info_plist = app_path / "Contents" / "Info.plist"
    info_plist.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"'
        ' "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        '  <key>CFBundleName</key><string>Steam Recommender</string>\n'
        '  <key>CFBundleExecutable</key><string>SteamRecommender</string>\n'
        '  <key>CFBundleIdentifier</key><string>com.local.steam-recommender</string>\n'
        '  <key>CFBundleVersion</key><string>1.0</string>\n'
        '</dict></plist>\n'
    )
    print(f"App bundle creado: {app_path}")


# ─── Linux ────────────────────────────────────────────────────────────────────

def setup_linux():
    desktop_path = Path.home() / "Desktop" / "steam-recommender.desktop"
    icon_path    = BASE_DIR / "assets" / "icon.png"

    desktop_path.write_text(
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=Steam Recommender\n"
        "Comment=Recomendaciones personalizadas de Steam\n"
        f"Exec={sys.executable} {BASE_DIR}/main.py\n"
        f"Path={BASE_DIR}\n"
        f"Icon={icon_path}\n"
        "Terminal=false\n"
        "Categories=Game;\n",
        encoding="utf-8",
    )
    desktop_path.chmod(0o755)
    print(f"Archivo .desktop creado: {desktop_path}")


# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"Configurando Steam Recommender en: {BASE_DIR}\n")

    if sys.platform == "win32":
        setup_windows()
    elif sys.platform == "darwin":
        setup_macos()
    else:
        setup_linux()

    print("\nListo. Ejecuta 'python main.py' o usa el acceso directo.")
