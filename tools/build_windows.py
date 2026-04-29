import shutil
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build"
RELEASE_DIR = PROJECT_ROOT / "release"
ICON_PNG = PROJECT_ROOT / "assets" / "icon.png"
ICON_ICO = PROJECT_ROOT / "assets" / "icon.ico"
SPEC_FILE = PROJECT_ROOT / "SteamRecommender.spec"


def ensure_icon() -> None:
    if ICON_ICO.exists() or not ICON_PNG.exists():
        return
    try:
        from PIL import Image

        img = Image.open(ICON_PNG)
        img.save(ICON_ICO, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
        print(f"Ícono generado: {ICON_ICO}")
    except Exception as exc:
        print(f"No se pudo generar icon.ico desde icon.png: {exc}")


def clean_previous_builds() -> None:
    for path in (DIST_DIR, BUILD_DIR):
        if path.exists():
            try:
                shutil.rmtree(path)
                print(f"Limpiado: {path}")
            except PermissionError as exc:
                raise PermissionError(
                    f"No se pudo limpiar '{path}'. Seguramente hay un ejecutable o DLL del build anterior en uso.\n"
                    f"Cierra Steam Recommender, cualquier ventana abierta desde dist\\, y vuelve a intentar.\n"
                    f"Archivo bloqueado: {exc.filename or path}"
                ) from exc
    RELEASE_DIR.mkdir(exist_ok=True)


def build_executable() -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC_FILE)]
    print("Ejecutando:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=PROJECT_ROOT)


def main() -> int:
    try:
        ensure_icon()
        clean_previous_builds()
        build_executable()
        print("\nBuild completado.")
        print(f"Salida: {DIST_DIR / 'Steam Recommender'}")
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"\nFalló PyInstaller con código {exc.returncode}.")
        return exc.returncode or 1
    except ModuleNotFoundError as exc:
        print(f"\nFalta dependencia de build: {exc}. Instala requirements-build.txt")
        return 1
    except Exception as exc:
        print(f"\nBuild falló: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
