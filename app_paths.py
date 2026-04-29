"""
app_paths.py
------------
Resuelve rutas de la aplicación y de los datos del usuario.

En desarrollo, seguimos usando la carpeta local del proyecto.
Cuando la app está empaquetada, los datos del usuario se guardan en
%LOCALAPPDATA%/Steam Recommender para evitar problemas de permisos.
"""

from __future__ import annotations

import os
import shutil
import sys
import builtins
from pathlib import Path

APP_NAME = "Steam Recommender"

if getattr(sys, "frozen", False):
    EXECUTABLE_DIR = Path(sys.executable).parent
    BASE_DIR = Path(getattr(sys, "_MEIPASS", EXECUTABLE_DIR))
else:
    EXECUTABLE_DIR = Path(__file__).parent
    BASE_DIR = Path(__file__).parent


def _resolve_user_root() -> Path:
    custom = os.getenv("SR_USER_DIR")
    if custom:
        return Path(custom).expanduser()

    if getattr(sys, "frozen", False):
        local_appdata = os.getenv("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata) / APP_NAME
        appdata = os.getenv("APPDATA")
        if appdata:
            return Path(appdata) / APP_NAME

    return BASE_DIR


USER_ROOT = _resolve_user_root()
DATA_DIR = USER_ROOT / "data"
CONFIG_FILE = USER_ROOT / "config.json"
LEGACY_DATA_DIR = EXECUTABLE_DIR / "data"


def configure_stdio() -> None:
    """
    Evita que nombres de juegos con Unicode rompan prints/logs en Windows con
    codepages limitadas. Si no se puede reconfigurar, falla en silencio.
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if not stream or not hasattr(stream, "reconfigure"):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass


def configure_safe_print() -> None:
    """
    Evita que print(...) explote por UnicodeEncodeError en entornos Windows
    con codepages limitadas o stdout especial del runtime empaquetado.
    """
    original_print = builtins.print

    def safe_print(*args, **kwargs):
        try:
            return original_print(*args, **kwargs)
        except UnicodeEncodeError:
            stream = kwargs.get("file", sys.stdout)
            if stream is None:
                return
            sep = kwargs.get("sep", " ")
            end = kwargs.get("end", "\n")
            text = sep.join(str(arg) for arg in args)
            encoding = getattr(stream, "encoding", None) or "utf-8"
            try:
                text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
            except Exception:
                text = text.encode("ascii", errors="replace").decode("ascii", errors="replace")
            stream.write(text)
            stream.write(end)

    builtins.print = safe_print


def _candidate_cert_paths() -> list[Path]:
    roots = []
    for root in {
        BASE_DIR,
        EXECUTABLE_DIR,
        EXECUTABLE_DIR / "_internal",
        Path(getattr(sys, "_MEIPASS", BASE_DIR)),
    }:
        if root and root not in roots:
            roots.append(root)

    candidates: list[Path] = []
    for root in roots:
        candidates.append(root / "certifi" / "cacert.pem")
        candidates.append(root / "_internal" / "certifi" / "cacert.pem")
    return candidates


def configure_tls_certificates() -> None:
    """
    En builds empaquetados, fija un bundle TLS válido para requests/certifi.
    Evita errores de 'invalid path' cuando PyInstaller reubica cacert.pem.
    """
    for candidate in _candidate_cert_paths():
        if candidate.exists():
            cert_path = str(candidate)
            os.environ["SSL_CERT_FILE"] = cert_path
            os.environ["REQUESTS_CA_BUNDLE"] = cert_path
            try:
                import certifi
                import certifi.core

                certifi.core.where = lambda: cert_path
                certifi.where = lambda: cert_path
            except Exception:
                pass
            return


def ensure_app_dirs() -> None:
    USER_ROOT.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def migrate_legacy_data() -> None:
    """
    Copia datos del esquema viejo (junto al exe/proyecto) a la carpeta
    de usuario cuando corresponde. No sobrescribe archivos existentes.
    """
    ensure_app_dirs()

    if LEGACY_DATA_DIR.resolve() == DATA_DIR.resolve():
        return
    if not LEGACY_DATA_DIR.exists():
        return

    for src in LEGACY_DATA_DIR.iterdir():
        dst = DATA_DIR / src.name
        if dst.exists():
            continue
        try:
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        except Exception:
            # La migración es best-effort; no debe romper la app.
            continue


configure_stdio()
configure_safe_print()
configure_tls_certificates()
