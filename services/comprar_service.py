"""
comprar_service.py
------------------
Servicio dedicado para recomendaciones de "Para comprar".
Separa la obtención del catálogo (Store API) del scoring, y permite
actualización en background para no bloquear otras recomendaciones.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from app_logger import get_logger
from app_paths import DATA_DIR
from store_fetcher import fetch_store_catalog
from recommender import recommend

LOGGER = get_logger("comprar_service")

_refresh_lock = threading.Lock()
_refresh_thread: threading.Thread | None = None
_refresh_state = {
    "running": False,
    "last_error": None,
    "last_started": None,
    "last_finished": None,
}


def _load_catalog(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _run_refresh(
    owned_ids: set[int],
    top_genres: list[str],
    top_tags: list[str],
    seed_appids: list[int],
    seed_core_tags: list[str],
    api_key: str | None,
    include_top_sellers: bool,
    include_specials: bool,
    on_progress=None,
    on_complete=None,
) -> None:
    try:
        _refresh_state["running"] = True
        _refresh_state["last_error"] = None
        _refresh_state["last_started"] = int(time.time())
        fetch_store_catalog(
            owned_ids,
            top_genres,
            top_tags=top_tags,
            seed_appids=seed_appids,
            seed_core_tags=seed_core_tags,
            api_key=api_key,
            include_top_sellers=include_top_sellers,
            include_specials=include_specials,
            on_progress=on_progress,
        )
    except Exception as exc:
        _refresh_state["last_error"] = str(exc)
        LOGGER.exception("Falló actualización de catálogo (background)")
    finally:
        _refresh_state["running"] = False
        _refresh_state["last_finished"] = int(time.time())
        if on_complete:
            try:
                on_complete(_refresh_state.get("last_error"))
            except Exception:
                pass


def start_catalog_refresh(
    owned_ids: set[int],
    top_genres: list[str],
    top_tags: list[str],
    seed_appids: list[int],
    seed_core_tags: list[str],
    api_key: str | None,
    include_top_sellers: bool,
    include_specials: bool,
    on_progress=None,
    on_complete=None,
) -> bool:
    """
    Inicia la actualización del catálogo en background.
    Retorna True si se inició, False si ya estaba corriendo.
    """
    global _refresh_thread
    with _refresh_lock:
        if _refresh_state["running"] and _refresh_thread and _refresh_thread.is_alive():
            return False
        _refresh_thread = threading.Thread(
            target=_run_refresh,
            args=(
                owned_ids,
                top_genres,
                top_tags,
                seed_appids,
                seed_core_tags,
                api_key,
                include_top_sellers,
                include_specials,
                on_progress,
                on_complete,
            ),
            daemon=True,
        )
        _refresh_thread.start()
        return True


def get_refresh_state() -> dict:
    """Estado simple para UI/debug."""
    return dict(_refresh_state)


def run_comprar(
    games: list[dict],
    ratings: dict,
    not_interested_ids: set[int],
    catalog: list[dict],
    n: int = 100,
    profile: str = "balanced",
    custom_weights: dict | None = None,
    half_life_months: float = 12.0,
    sub_profile_name: str = "",
) -> dict:
    """Score de comprar usando catálogo ya disponible (sin fetch)."""
    return recommend(
        games,
        catalog,
        ratings,
        mode="comprar",
        profile=str(profile),
        custom_weights=custom_weights,
        n=int(n),
        not_interested_ids=not_interested_ids,
        half_life_months=float(half_life_months),
        sub_profile_name=str(sub_profile_name or ""),
    )


def load_or_empty_catalog() -> list[dict]:
    return _load_catalog(DATA_DIR / "store_catalog.json")
