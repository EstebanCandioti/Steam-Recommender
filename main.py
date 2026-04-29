"""
Steam Recommender — main.py
---------------------------
Ventana nativa con pywebview que carga el dashboard HTML/JS.

Ejecutar:
    pythonw main.py    (sin consola, recomendado en Windows)
    python  main.py    (con consola, útil para debug)
"""

import json
import os
import sys
import threading
import time
from pathlib import Path

import webview
from webview.menu import Menu, MenuAction, MenuSeparator
from app_logger import get_logger
from app_paths import BASE_DIR, CONFIG_FILE, DATA_DIR, ensure_app_dirs, migrate_legacy_data

# ─── Rutas ────────────────────────────────────────────────────────────────────
migrate_legacy_data()
ensure_app_dirs()
ASSETS_DIR       = BASE_DIR / "assets"
UI_DIR           = BASE_DIR / "ui"
WINDOW_STATE_FILE   = DATA_DIR / "window_state.json"
GAMES_FILE          = DATA_DIR / "steam_games.json"
RATINGS_FILE        = DATA_DIR / "ratings.json"
RECOMM_PROFILE_FILE = DATA_DIR / "recomm_profile.json"
APP_CONFIG_FILE     = CONFIG_FILE
SHARED_FRIENDS_FILE = DATA_DIR / "shared_friends.json"
SHARED_GAMES_FILE   = DATA_DIR / "shared_games.json"
SHARED_DETAILS_TTL_SEC = 14 * 24 * 60 * 60
SHARED_PAGE_TTL_SEC = 7 * 24 * 60 * 60
SHARED_ACH_TTL_SEC = 30 * 24 * 60 * 60
LOGGER = get_logger("main")

window = None  # referencia global para acceder desde callbacks de menú


# ─── API Python → JS ──────────────────────────────────────────────────────────

class SteamAPI:
    """Métodos expuestos a JavaScript vía window.pywebview.api.*"""

    def _read_app_config_payload(self) -> dict:
        if not APP_CONFIG_FILE.exists():
            return {}
        try:
            with open(APP_CONFIG_FILE, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # ─── Feedback implícito ──────────────────────────────────────────────────
    def _record_feedback(self, appid: int, signal: float, reason: str) -> None:
        """
        Fire-and-forget: busca los tags del juego (biblioteca o catálogo)
        y registra la señal de feedback. No bloquea la UI.
        """
        try:
            from recommender import save_feedback_signal
            aid = int(appid)
            tags: list[str] = []
            # Buscar en biblioteca primero
            if GAMES_FILE.exists():
                with open(GAMES_FILE, encoding="utf-8") as f:
                    games = json.load(f)
                for g in games:
                    if g.get("appid") == aid:
                        tags = g.get("tags") or g.get("genres", [])
                        break
            # Si no está en biblioteca, buscar en catálogo
            if not tags:
                catalog_path = DATA_DIR / "store_catalog.json"
                if catalog_path.exists():
                    with open(catalog_path, encoding="utf-8") as f:
                        catalog = json.load(f)
                    for g in catalog:
                        if g.get("appid") == aid:
                            tags = g.get("tags") or g.get("genres", [])
                            break
            if tags:
                save_feedback_signal(aid, tags, signal, reason)
        except Exception:
            pass

    def get_feedback_summary(self):
        """
        Retorna top 5 tags con ajuste positivo y top 5 con ajuste negativo
        del perfil de feedback implícito.
        """
        try:
            from recommender import load_feedback_profile
            data = load_feedback_profile()
            adjustments = data.get("tag_adjustments", {})
            sorted_tags = sorted(adjustments.items(), key=lambda x: x[1])
            negative = [{"tag": t, "score": round(s, 3)} for t, s in sorted_tags[:5] if s < 0]
            positive = [{"tag": t, "score": round(s, 3)} for t, s in reversed(sorted_tags[-5:]) if s > 0]
            total_signals = len(data.get("game_signals", {}))
            return {"positive": positive, "negative": negative, "total_signals": total_signals}
        except Exception as e:
            return {"positive": [], "negative": [], "total_signals": 0, "error": str(e)}

    def get_sub_profiles(self):
        """Devuelve la lista de sub-perfiles persistidos o generados."""
        try:
            from recommender import get_sub_profiles
            games = self.load_games()
            ratings = self.load_ratings()
            return get_sub_profiles(games, ratings)
        except Exception as e:
            LOGGER.warning("No se pudieron cargar sub-perfiles", exc_info=True)
            return {"error": str(e)}

    def reset_feedback(self):
        """Elimina el perfil de feedback implícito."""
        try:
            path = DATA_DIR / "feedback_profile.json"
            if path.exists():
                path.unlink()
            return {"ok": True}
        except Exception as e:
            LOGGER.exception("reset_feedback falló")
            return {"error": str(e)}

    def load_games(self):
        """Lee data/steam_games.json y suma biblioteca compartida si existe."""
        owned = []
        if GAMES_FILE.exists():
            try:
                with open(GAMES_FILE, encoding="utf-8") as f:
                    owned = json.load(f)
            except Exception:
                owned = []
        for g in owned:
            if isinstance(g, dict) and not g.get("library_source"):
                g["library_source"] = "owned"

        shared = []
        if SHARED_GAMES_FILE.exists():
            try:
                with open(SHARED_GAMES_FILE, encoding="utf-8") as f:
                    shared = json.load(f)
            except Exception:
                shared = []

        # Enriquecer shared con datos del catálogo si existe
        catalog_map = {}
        catalog_path = DATA_DIR / "store_catalog.json"
        if catalog_path.exists():
            try:
                with open(catalog_path, encoding="utf-8") as f:
                    catalog = json.load(f)
                for g in catalog:
                    if isinstance(g, dict) and "appid" in g:
                        catalog_map[int(g["appid"])] = g
            except Exception:
                catalog_map = {}

        owned_ids = {int(g.get("appid")) for g in owned if isinstance(g, dict) and g.get("appid") is not None}
        merged_shared = []
        for g in shared:
            if not isinstance(g, dict):
                continue
            aid = g.get("appid")
            if aid is None or int(aid) in owned_ids:
                continue
            g["library_source"] = "shared"
            if aid in catalog_map:
                src = catalog_map[aid]
                for key in ("tags", "genres", "categories", "metacritic", "header_image", "price_usd", "price_original_usd", "discount_pct", "is_free", "release_date"):
                    if g.get(key) in (None, [], ""):
                        g[key] = src.get(key)
            merged_shared.append(g)

        return owned + merged_shared

    def save_rating(self, appid, rating, comment=""):
        """Guarda (o actualiza) el rating de un juego en data/ratings.json."""
        DATA_DIR.mkdir(exist_ok=True)
        ratings = {}
        if RATINGS_FILE.exists():
            try:
                with open(RATINGS_FILE, encoding="utf-8") as f:
                    ratings = json.load(f)
            except Exception:
                pass
        ratings[str(appid)] = {"rating": float(rating), "comment": str(comment)}
        with open(RATINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(ratings, f, ensure_ascii=False, indent=2)
        # Señal de feedback implícito
        r = float(rating)
        if r >= 4:
            self._record_feedback(appid, +1.0, "rating_high")
        elif r <= 2:
            self._record_feedback(appid, -0.7, "rating_low")
        return {"ok": True}

    def load_ratings(self):
        """Devuelve todos los ratings guardados como dict {appid: {rating, comment}}."""
        if not RATINGS_FILE.exists():
            return {}
        try:
            with open(RATINGS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def load_recomm_profile(self):
        """Devuelve el perfil de recomendación guardado, o None si no existe."""
        if not RECOMM_PROFILE_FILE.exists():
            return None
        try:
            with open(RECOMM_PROFILE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def load_app_config(self):
        """Devuelve la configuración persistida del usuario para la app."""
        env_steam_id = str(os.getenv("STEAM_ID", "") or "")
        env_api_key = str(os.getenv("STEAM_API_KEY", "") or "")
        data = self._read_app_config_payload()
        try:
            steam_id = str(data.get("steam_id") or env_steam_id or "")
            steam_api_key = str(data.get("steam_api_key") or env_api_key or "")
            return {
                "steam_id": steam_id,
                "steam_api_key": steam_api_key,
                "configured": bool(steam_id and steam_api_key),
                "data_dir": str(DATA_DIR),
                "ui_filters": data.get("ui_filters", {}),
            }
        except Exception:
            LOGGER.warning("No se pudo leer config.json; usando fallback de entorno", exc_info=True)
            return {
                "steam_id": env_steam_id,
                "steam_api_key": env_api_key,
                "configured": bool(env_steam_id and env_api_key),
                "data_dir": str(DATA_DIR),
                "ui_filters": {},
            }

    def save_app_config(self, steam_id, steam_api_key):
        """Guarda Steam ID y API Key del usuario en la carpeta de datos local."""
        try:
            ensure_app_dirs()
            payload = self._read_app_config_payload()
            payload.update({
                "steam_id": str(steam_id or "").strip(),
                "steam_api_key": str(steam_api_key or "").strip(),
                "updated_at": int(time.time()),
            })
            with open(APP_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return {"ok": True}
        except Exception as e:
            LOGGER.exception("No se pudo guardar app config")
            return {"error": str(e)}

    def save_ui_filters(self, filters):
        """Guarda el estado persistente de filtros/orden de la UI."""
        try:
            ensure_app_dirs()
            payload = self._read_app_config_payload()
            payload["ui_filters"] = filters if isinstance(filters, dict) else {}
            payload["updated_at"] = int(time.time())
            with open(APP_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return {"ok": True}
        except Exception as e:
            LOGGER.exception("No se pudieron guardar ui_filters")
            return {"error": str(e)}

    def load_shared_friends(self):
        try:
            if SHARED_FRIENDS_FILE.exists():
                with open(SHARED_FRIENDS_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    data = data.get("friends", [])
                return data if isinstance(data, list) else []
            return []
        except Exception as e:
            return {"error": str(e)}

    def save_shared_friends(self, friends):
        try:
            ids = []
            for item in friends if isinstance(friends, list) else []:
                s = str(item).strip()
                if s:
                    ids.append(s)
            payload = {"updated_at": int(time.time()), "friends": ids}
            with open(SHARED_FRIENDS_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return {"ok": True, "count": len(ids)}
        except Exception as e:
            LOGGER.exception("No se pudieron guardar friends compartidos")
            return {"error": str(e)}

    def fetch_shared_library(self):
        try:
            LOGGER.info("fetch_shared_library: inicio")
            def emit_shared_start(message: str):
                try:
                    if window:
                        window.evaluate_js(
                            f"window.onSharedFetchStart && window.onSharedFetchStart({json.dumps(message)})"
                        )
                except Exception:
                    pass

            def emit_shared_progress(current: int, total: int, label: str):
                try:
                    if window:
                        window.evaluate_js(
                            "window.onSharedFetchProgress && window.onSharedFetchProgress("
                            f"{int(current)}, {int(total)}, {json.dumps(label)})"
                        )
                except Exception:
                    pass

            def emit_shared_complete(payload: dict):
                try:
                    if window:
                        window.evaluate_js(
                            f"window.onSharedFetchComplete && window.onSharedFetchComplete({json.dumps(payload)})"
                        )
                except Exception:
                    pass

            def emit_shared_error(message: str):
                try:
                    if window:
                        window.evaluate_js(
                            f"window.onSharedFetchError && window.onSharedFetchError({json.dumps(message)})"
                        )
                except Exception:
                    pass

            emit_shared_start("Preparando importación de biblioteca compartida...")
            app_cfg = self.load_app_config()
            api_key = app_cfg.get("steam_api_key") or None
            if not api_key:
                LOGGER.warning("fetch_shared_library: falta API key")
                emit_shared_error("Falta Steam API Key.")
                return {"error": "Falta Steam API Key."}
            friends = self.load_shared_friends()
            if isinstance(friends, dict) and friends.get("error"):
                LOGGER.warning("fetch_shared_library: error load_shared_friends=%s", friends.get("error"))
                emit_shared_error(str(friends.get("error")))
                return friends
            if not friends:
                LOGGER.warning("fetch_shared_library: no hay IDs cargadas")
                emit_shared_error("No hay IDs cargadas.")
                return {"error": "No hay IDs cargadas."}

            from steam_fetcher import (
                get_owned_games,
                resolve_vanity_url,
                get_recently_played_games,
                get_player_achievements,
                get_app_details,
                get_store_page_metadata,
                sanitize_tags,
                LIBRARY_TAGS_VERSION,
                SLEEP_STORE_API,
                SLEEP_STORE_PAGE,
                SLEEP_WEB_API,
            )
            # Biblioteca local para enriquecer si ya tenemos metadata propia
            library_map = {}
            if GAMES_FILE.exists():
                try:
                    with open(GAMES_FILE, encoding="utf-8") as f:
                        owned = json.load(f)
                    for g in owned:
                        if isinstance(g, dict) and "appid" in g:
                            library_map[int(g["appid"])] = g
                    LOGGER.info("fetch_shared_library: biblioteca local cargada (%d juegos)", len(library_map))
                except Exception:
                    library_map = {}
                    LOGGER.warning("fetch_shared_library: no se pudo leer steam_games.json", exc_info=True)

            # Catálogo local para enriquecer si la Store API falla o tarda
            catalog_map = {}
            catalog_path = DATA_DIR / "store_catalog.json"
            if catalog_path.exists():
                try:
                    with open(catalog_path, encoding="utf-8") as f:
                        catalog = json.load(f)
                    for g in catalog:
                        if isinstance(g, dict) and "appid" in g:
                            catalog_map[int(g["appid"])] = g
                    LOGGER.info("fetch_shared_library: catálogo local cargado (%d items)", len(catalog_map))
                except Exception:
                    catalog_map = {}
                    LOGGER.warning("fetch_shared_library: no se pudo leer store_catalog.json", exc_info=True)
            existing_shared_map = {}
            if SHARED_GAMES_FILE.exists():
                try:
                    with open(SHARED_GAMES_FILE, encoding="utf-8") as f:
                        existing_shared = json.load(f)
                    for g in existing_shared if isinstance(existing_shared, list) else []:
                        if isinstance(g, dict) and g.get("appid") is not None:
                            existing_shared_map[int(g["appid"])] = g
                    LOGGER.info("fetch_shared_library: shared cache cargado (%d juegos)", len(existing_shared_map))
                except Exception:
                    existing_shared_map = {}
                    LOGGER.warning("fetch_shared_library: no se pudo leer shared_games.json", exc_info=True)

            shared_map = {}
            recent_games = get_recently_played_games(api_key, app_cfg.get("steam_id"))
            LOGGER.info("fetch_shared_library: recently_played=%d", len(recent_games))
            recent_map = {int(g["appid"]): g for g in recent_games if "appid" in g}
            for sid in friends:
                sid_str = str(sid).strip()
                steam_id = sid_str
                if not sid_str.isdigit():
                    resolved = resolve_vanity_url(api_key, sid_str)
                    if resolved:
                        steam_id = resolved
                        LOGGER.info("fetch_shared_library: vanity %s -> %s", sid_str, steam_id)
                    else:
                        LOGGER.warning("fetch_shared_library: vanity %s no resolvió", sid_str)
                games = get_owned_games(api_key, str(steam_id))
                LOGGER.info("fetch_shared_library: owned_games %s -> %d", steam_id, len(games))
                for g in games:
                    aid = int(g.get("appid"))
                    if aid not in shared_map:
                        base_entry = existing_shared_map.get(aid, {})
                        shared_map[aid] = {
                            "appid": aid,
                            "name": base_entry.get("name") or g.get("name", f"App {aid}"),
                            "playtime_hours": float(base_entry.get("playtime_hours", 0.0) or 0.0),
                            "playtime_2weeks_hours": float(base_entry.get("playtime_2weeks_hours", 0.0) or 0.0),
                            "tags": list(base_entry.get("tags", []) or []),
                            "genres": list(base_entry.get("genres", []) or []),
                            "categories": list(base_entry.get("categories", []) or []),
                            "library_source": "shared",
                            "shared_from": [str(steam_id)],
                            "shared_from_input": [sid_str],
                        }
                        # Reutilizar metadata existente para modo incremental
                        for key in (
                            "metacritic", "header_image", "price_usd", "price_original_usd",
                            "discount_pct", "is_free", "release_date", "short_desc",
                            "developers", "publishers", "review_score", "review_total",
                            "tag_source", "achievements_unlocked", "achievements_total",
                            "achievement_ratio",
                        ):
                            if key in base_entry:
                                shared_map[aid][key] = base_entry.get(key)
                    else:
                        shared_map[aid]["shared_from"].append(str(steam_id))
                        shared_map[aid]["shared_from_input"].append(sid_str)
                time.sleep(SLEEP_WEB_API)

            shared_list = list(shared_map.values())
            LOGGER.info("fetch_shared_library: candidatos únicos=%d", len(shared_list))
            emit_shared_progress(0, 1, "Revisando cache de biblioteca compartida...")
            details_fetched = 0
            page_fetched = 0
            achievements_fetched = 0
            prefill_from_library = 0
            prefill_from_catalog = 0
            details_failed = 0
            page_failed = 0
            reused_from_cache = 0
            new_entries = 0
            start_ts = time.time()
            total = len(shared_list)
            log_every = 25

            metadata_keys = (
                "tags", "genres", "categories", "metacritic", "header_image",
                "price_usd", "price_original_usd", "discount_pct", "is_free",
                "release_date", "short_desc", "developers", "publishers",
                "review_score", "review_total", "tag_source",
            )

            pending_entries = []
            for entry in shared_list:
                aid = int(entry["appid"])
                entry["shared_from"] = sorted(set(str(x) for x in (entry.get("shared_from") or [])))
                entry["shared_from_input"] = sorted(set(str(x) for x in (entry.get("shared_from_input") or [])))
                if aid in existing_shared_map:
                    reused_from_cache += 1
                else:
                    new_entries += 1
                entry["tags"] = sanitize_tags(entry.get("tags"))
                if (
                    entry.get("tags")
                    and entry.get("shared_tags_version") != LIBRARY_TAGS_VERSION
                    and entry.get("tag_source") != "steamspy"
                ):
                    entry["shared_tags_version"] = LIBRARY_TAGS_VERSION

                meta = entry.get("_shared_meta")
                if not isinstance(meta, dict):
                    meta = {}
                recent = recent_map.get(aid)
                if recent:
                    entry["playtime_2weeks_hours"] = round((recent.get("playtime_2weeks", 0) or 0) / 60, 2)
                    if "playtime_forever" in recent and entry.get("playtime_hours", 0.0) <= 0:
                        entry["playtime_hours"] = round((recent.get("playtime_forever", 0) or 0) / 60, 2)

                # Prefill con biblioteca propia si existe
                if aid in library_map:
                    src = library_map[aid]
                    prefill_from_library += 1
                    for key in metadata_keys:
                        if entry.get(key) in (None, [], ""):
                            entry[key] = src.get(key)

                # Prefill con catálogo local si existe
                if aid in catalog_map:
                    src = catalog_map[aid]
                    prefill_from_catalog += 1
                    for key in metadata_keys:
                        if entry.get(key) in (None, [], ""):
                            entry[key] = src.get(key)

                details_attempted = bool(meta.get("details_ts"))
                page_attempted = bool(meta.get("page_ts"))
                ach_attempted = bool(meta.get("ach_ts"))

                needs_details = (not details_attempted) and any(
                    entry.get(key) in (None, [], "")
                    for key in ("genres", "categories", "header_image", "short_desc")
                )
                if not needs_details:
                    meta.setdefault("details_ts", int(time.time()))

                needs_tags = (not page_attempted) and (
                    (not entry.get("tags")) or (
                        entry.get("shared_tags_version") != LIBRARY_TAGS_VERSION
                        and entry.get("tag_source") == "steamspy"
                    )
                )
                needs_reviews = (
                    (not page_attempted)
                    and entry.get("review_total") in (None, 0)
                )
                if not (needs_tags or needs_reviews):
                    meta.setdefault("page_ts", int(time.time()))

                if not entry.get("tags") and entry.get("genres"):
                    entry["tags"] = list(entry.get("genres", []))
                    entry["tag_source"] = entry.get("tag_source") or "genres_fallback"
                    entry["shared_tags_version"] = LIBRARY_TAGS_VERSION
                    needs_tags = False

                if float(entry.get("playtime_hours", 0.0) or 0.0) < 1.5:
                    entry.pop("achievements_unlocked", None)
                    entry.pop("achievements_total", None)
                    entry.pop("achievement_ratio", None)
                    meta.pop("ach_ts", None)
                    needs_achievements = False
                else:
                    needs_achievements = (not ach_attempted) and "achievement_ratio" not in entry
                    if not needs_achievements:
                        meta.setdefault("ach_ts", int(time.time()))

                entry["_shared_meta"] = meta
                entry["_shared_needs_details"] = needs_details
                entry["_shared_needs_page"] = needs_tags or needs_reviews
                entry["_shared_needs_achievements"] = needs_achievements
                if needs_details or needs_tags or needs_reviews or needs_achievements:
                    pending_entries.append(entry)

            pending_total = len(pending_entries)
            if pending_total == 0:
                emit_shared_progress(1, 1, "No hay juegos compartidos pendientes de metadata.")
            else:
                emit_shared_progress(0, pending_total, "Descargando solo juegos pendientes...")

            for idx, entry in enumerate(pending_entries, start=1):
                aid = int(entry["appid"])
                meta = entry.get("_shared_meta")
                if not isinstance(meta, dict):
                    meta = {}

                needs_details = bool(entry.pop("_shared_needs_details", False))
                needs_page = bool(entry.pop("_shared_needs_page", False))
                needs_achievements = bool(entry.pop("_shared_needs_achievements", False))

                if needs_details:
                    details = get_app_details(aid)
                    time.sleep(SLEEP_STORE_API)
                    if details:
                        details_fetched += 1
                        entry["genres"] = details.get("genres", []) or entry.get("genres", [])
                        entry["categories"] = details.get("categories", []) or entry.get("categories", [])
                        entry["metacritic"] = details.get("metacritic")
                        entry["price_usd"] = details.get("price_usd")
                        entry["price_original_usd"] = details.get("price_original_usd")
                        entry["discount_pct"] = details.get("discount_percent", 0)
                        entry["is_free"] = details.get("is_free", False)
                        entry["release_date"] = details.get("release_date", "")
                        entry["developers"] = details.get("developers", [])
                        entry["publishers"] = details.get("publishers", [])
                        entry["header_image"] = details.get("header_image", "")
                        entry["short_desc"] = details.get("short_desc", entry.get("short_desc", ""))
                    else:
                        details_failed += 1
                    meta["details_ts"] = int(time.time())

                if needs_page:
                    page_meta = get_store_page_metadata(aid)
                    time.sleep(SLEEP_STORE_PAGE)
                    if page_meta:
                        page_fetched += 1
                        entry["tags"] = page_meta.get("tags", []) or entry.get("tags", [])
                        entry["review_score"] = page_meta.get("review_score", entry.get("review_score"))
                        entry["review_total"] = page_meta.get("review_total", entry.get("review_total"))
                        entry["tag_source"] = "store_page"
                        entry["shared_tags_version"] = LIBRARY_TAGS_VERSION
                    else:
                        page_failed += 1
                    meta["page_ts"] = int(time.time())

                if not entry.get("tags") and entry.get("genres"):
                    entry["tags"] = list(entry.get("genres", []))
                    entry["tag_source"] = entry.get("tag_source") or "genres_fallback"
                    entry["shared_tags_version"] = LIBRARY_TAGS_VERSION

                if needs_achievements:
                    ach = get_player_achievements(api_key, app_cfg.get("steam_id"), aid)
                    if ach:
                        achievements_fetched += 1
                        entry["achievements_unlocked"] = ach.get("achievements_unlocked", 0)
                        entry["achievements_total"] = ach.get("achievements_total", 0)
                        entry["achievement_ratio"] = ach.get("achievement_ratio", 0.0)
                    else:
                        # Evita reintentos infinitos en cada update si la API no devuelve logros.
                        entry.setdefault("achievements_unlocked", 0)
                        entry.setdefault("achievements_total", 0)
                        entry.setdefault("achievement_ratio", 0.0)
                    meta["ach_ts"] = int(time.time())
                entry["_shared_meta"] = meta
                if idx % log_every == 0 or idx == pending_total:
                    elapsed = time.time() - start_ts
                    LOGGER.info(
                        "fetch_shared_library: progreso pendientes %d/%d (%.1fs) details ok=%d fail=%d page ok=%d fail=%d",
                        idx,
                        pending_total,
                        elapsed,
                        details_fetched,
                        details_failed,
                        page_fetched,
                        page_failed,
                    )
                emit_shared_progress(idx, max(1, pending_total), entry.get("name", f"App {aid}"))

            for entry in shared_list:
                entry.pop("_shared_needs_details", None)
                entry.pop("_shared_needs_page", None)
                entry.pop("_shared_needs_achievements", None)
            with open(SHARED_GAMES_FILE, "w", encoding="utf-8") as f:
                json.dump(shared_list, f, ensure_ascii=False, indent=2)
            LOGGER.info(
                "fetch_shared_library: listo total=%d new=%d reused=%d details=%d page=%d achievements=%d prefill_library=%d prefill_catalog=%d details_fail=%d page_fail=%d",
                len(shared_list),
                new_entries,
                reused_from_cache,
                details_fetched,
                page_fetched,
                achievements_fetched,
                prefill_from_library,
                prefill_from_catalog,
                details_failed,
                page_failed,
            )
            payload = {
                "ok": True,
                "total": len(shared_list),
                "new_entries": new_entries,
                "reused_entries": reused_from_cache,
                "details_fetched": details_fetched,
                "page_fetched": page_fetched,
                "achievements_fetched": achievements_fetched,
                "prefill_library": prefill_from_library,
                "prefill_catalog": prefill_from_catalog,
            }
            emit_shared_complete(payload)
            return payload
        except Exception as e:
            LOGGER.exception("Falló fetch_shared_library")
            try:
                emit_shared_error(str(e))
            except Exception:
                pass
            return {"error": str(e)}

    def save_recomm_profile(self, profile, weights, half_life_months=None):
        """
        Guarda el perfil de recomendación seleccionado.
        profile: str ("balanced" | "relax" | "explore" | "value" | "custom")
        weights: list[int] con los 4 valores de los sliders (0–100)
        half_life_months: float | None — sensibilidad temporal (default 12.0)
        """
        try:
            DATA_DIR.mkdir(exist_ok=True)
            data = {"profile": str(profile), "weights": weights}
            if half_life_months is not None:
                data["half_life_months"] = float(half_life_months)
            with open(RECOMM_PROFILE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f)
            return True
        except Exception as e:
            LOGGER.exception("run_recommender_library falló")
            return {"error": str(e)}

    def _get_half_life(self) -> float:
        """Lee half_life_months del perfil guardado, con default 12.0."""
        saved = self.load_recomm_profile()
        if saved and "half_life_months" in saved:
            try:
                return float(saved["half_life_months"])
            except Exception:
                pass
        return 12.0

    def run_recommender(
        self,
        category=None,
        n=100,
        profile="balanced",
        custom_weights=None,
        purchase_sources=None,
        sub_profile_name=None,
    ):
        """Modo compra deshabilitado: la app ahora solo recomienda desde biblioteca."""
        return {
            "error": "El modo 'Para comprar' fue removido. Usa 'Jugar a continuación'.",
            "results": [],
            "meta": {"mode_disabled": "purchase"},
        }

    def run_recommender_library(self, list_id=None, n=40, profile="balanced", custom_weights=None, sub_profile_name=None):
        """
        Recomienda juegos sin jugar (≤ 2h) dentro de la propia biblioteca.
        list_id: si se pasa, restringe candidatos a esa lista.
        profile: "balanced" | "relax" | "explore" | "value"
        custom_weights: {"w1": float, "w2": float, "w3": float, "w4": float} o None
        """
        try:
            from services.retomar_service import run_retomar
            games   = self.load_games()
            ratings = self.load_ratings()
            data = self._load_lists_raw()
            assignments = data.get("assignments", {})
            return run_retomar(
                games,
                ratings,
                list_id=list_id,
                list_assignments=assignments,
                n=int(n),
                profile=str(profile),
                custom_weights=custom_weights,
                half_life_months=self._get_half_life(),
                sub_profile_name=str(sub_profile_name or ""),
            )
        except Exception as e:
            return {"error": str(e)}

    def get_genres(self):
        """Devuelve la lista de géneros únicos ordenados de la biblioteca del usuario."""
        games = self.load_games()
        genres = sorted({g for game in games for g in game.get("genres", [])})
        return genres

    def get_profile_stats(self, half_life_months=None):
        """
        Compara el perfil histórico (sin decay) vs el perfil ajustado por tiempo.
        Retorna top 10 tags de cada uno para visualizar en estadísticas.
        """
        try:
            from recommender import (
                ACHIEVEMENT_BOOST_K,
                build_user_profile_with_decay,
                build_user_profile,
                compute_decay_weight,
                _informative_labels,
            )
            games = self.load_games()
            played = [g for g in games if g.get("playtime_hours", 0) > 2]
            if not played:
                played = games

            hl = float(half_life_months) if half_life_months is not None else self._get_half_life()

            raw = build_user_profile(played)  # sin decay (horas puras)
            decay = build_user_profile_with_decay(played, hl, use_achievement_boost=True)

            def top10(profile: dict) -> list[dict]:
                items = sorted(profile.items(), key=lambda x: x[1], reverse=True)[:10]
                return [{"tag": t, "weight": round(w, 4)} for t, w in items]

            ach_games = [
                g for g in played
                if int(g.get("achievements_total", 0) or 0) > 0
            ]
            avg_ratio = (
                sum(float(g.get("achievement_ratio", 0.0) or 0.0) for g in ach_games) / len(ach_games)
                if ach_games else 0.0
            )

            base_mass_by_tag: dict[str, float] = {}
            extra_mass_by_tag: dict[str, float] = {}
            games_by_tag: dict[str, int] = {}
            for game in ach_games:
                hours = float(game.get("playtime_hours", 0) or 0)
                ratio = float(game.get("achievement_ratio", 0.0) or 0.0)
                if hours <= 0 or ratio <= 0:
                    continue
                tags = _informative_labels(game)
                if not tags:
                    continue
                base_mass = hours * compute_decay_weight(game, hl)
                extra_mass = base_mass * ratio * ACHIEVEMENT_BOOST_K
                if extra_mass <= 0:
                    continue
                for tag in tags:
                    base_mass_by_tag[tag] = base_mass_by_tag.get(tag, 0.0) + base_mass
                    extra_mass_by_tag[tag] = extra_mass_by_tag.get(tag, 0.0) + extra_mass
                    games_by_tag[tag] = games_by_tag.get(tag, 0) + 1

            boosted_tags = []
            for tag, extra_mass in extra_mass_by_tag.items():
                base_mass = base_mass_by_tag.get(tag, 0.0)
                if base_mass <= 0:
                    continue
                boosted_tags.append({
                    "tag": tag,
                    "boost_pct": round((extra_mass / base_mass) * 100, 1),
                    "extra_weight": round(extra_mass, 2),
                    "games": games_by_tag.get(tag, 0),
                })
            boosted_tags = sorted(
                boosted_tags,
                key=lambda item: (item["extra_weight"], item["boost_pct"], item["games"]),
                reverse=True,
            )[:5]

            return {
                "top_tags_raw": top10(raw),
                "top_tags_decay": top10(decay),
                "half_life_months": hl,
                "achievements_summary": {
                    "games_with_data": len(ach_games),
                    "avg_ratio": round(avg_ratio, 4),
                    "boosted_tags": boosted_tags,
                },
            }
        except Exception as e:
            LOGGER.exception("get_profile_stats falló")
            return {
                "top_tags_raw": [],
                "top_tags_decay": [],
                "half_life_months": 12.0,
                "achievements_summary": {
                    "games_with_data": 0,
                    "avg_ratio": 0.0,
                    "boosted_tags": [],
                },
                "error": str(e),
            }

    def get_profile_breakdown(self, half_life_months=None):
        """
        Desglose del perfil efectivo del usuario: top 10 positivos + negativos,
        tags suprimidos, y pesos aplicados.
        """
        try:
            from recommender import (
                build_user_profile_with_decay, build_ratings_profile,
                load_feedback_profile, get_suppressed_tags,
                PROFILE_WEIGHTS, SUPPRESSED_TAG_THRESHOLD,
            )
            games   = self.load_games()
            ratings = self.load_ratings()
            feedback = load_feedback_profile()
            feedback_adj = feedback.get("tag_adjustments", {})
            hl = float(half_life_months) if half_life_months is not None else self._get_half_life()

            played = [g for g in games if g.get("playtime_hours", 0) > 2] or games
            base_profile    = build_user_profile_with_decay(played, hl)
            ratings_profile = build_ratings_profile(games, ratings)

            pw = PROFILE_WEIGHTS
            all_tags = set(base_profile) | set(ratings_profile) | set(feedback_adj)
            effective: dict[str, float] = {}
            for tag in all_tags:
                val = (
                    base_profile.get(tag, 0.0)    * pw["base"]     +
                    ratings_profile.get(tag, 0.0) * pw["ratings"]  +
                    feedback_adj.get(tag, 0.0)    * pw["feedback"]
                )
                if abs(val) >= 0.02:
                    effective[tag] = round(val, 4)

            suppressed = {t for t, v in effective.items() if v <= SUPPRESSED_TAG_THRESHOLD}

            items = sorted(effective.items(), key=lambda x: x[1])
            negatives = [
                {
                    "tag": t, "effective": round(v, 4),
                    "base":     round(base_profile.get(t, 0.0), 4),
                    "rating_adj": round(ratings_profile.get(t, 0.0), 4),
                    "feedback_adj": round(feedback_adj.get(t, 0.0), 4),
                }
                for t, v in items[:10] if v < 0
            ]
            positives = [
                {
                    "tag": t, "effective": round(v, 4),
                    "base":     round(base_profile.get(t, 0.0), 4),
                    "rating_adj": round(ratings_profile.get(t, 0.0), 4),
                    "feedback_adj": round(feedback_adj.get(t, 0.0), 4),
                }
                for t, v in reversed(items[-10:]) if v > 0
            ]

            return {
                "top_positive":      positives,
                "top_negative":      negatives,
                "suppressed_tags":   sorted(suppressed),
                "rated_games_count": len(ratings),
                "weights":           pw,
            }
        except Exception as e:
            LOGGER.exception("get_profile_breakdown falló")
            return {"top_positive": [], "top_negative": [], "suppressed_tags": [], "error": str(e)}

    def load_hidden(self):
        """Devuelve la lista de appids ocultos."""
        path = DATA_DIR / "hidden_games.json"
        if not path.exists():
            return []
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def hide_game(self, appid):
        """Agrega un juego a la lista de ocultos."""
        path   = DATA_DIR / "hidden_games.json"
        hidden = set(self.load_hidden())
        hidden.add(int(appid))
        DATA_DIR.mkdir(exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sorted(hidden), f)
        self._record_feedback(appid, -0.4, "hidden")
        return {"ok": True}

    def unhide_game(self, appid):
        """Quita un juego de la lista de ocultos."""
        path   = DATA_DIR / "hidden_games.json"
        hidden = set(self.load_hidden())
        hidden.discard(int(appid))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sorted(hidden), f)
        return {"ok": True}

    # ── Listas ────────────────────────────────────────────────────
    _DEFAULT_LISTS = [
        {"id": "playing",      "name": "Jugando"},
        {"id": "completed",    "name": "Terminados"},
        {"id": "want_to_play", "name": "A jugar"},
        {"id": "on_hold",      "name": "En pausa"},
        {"id": "dropped",      "name": "Abandonados"},
    ]
    _LISTS_FILE = DATA_DIR / "lists.json"

    def _load_lists_raw(self):
        if not self._LISTS_FILE.exists():
            return {"lists": self._DEFAULT_LISTS, "assignments": {}}
        try:
            with open(self._LISTS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            # Migrar formato muy viejo {key: [appids]}
            if "lists" not in data:
                assignments = {}
                for old_key, old_ids in data.items():
                    for aid in old_ids:
                        assignments[str(aid)] = [old_key]
                return {"lists": self._DEFAULT_LISTS, "assignments": assignments}
            # Normalizar: string → array (migración a multi-lista)
            for key, val in data.get("assignments", {}).items():
                if isinstance(val, str):
                    data["assignments"][key] = [val]
            return data
        except Exception:
            return {"lists": self._DEFAULT_LISTS, "assignments": {}}

    def _save_lists_raw(self, data):
        DATA_DIR.mkdir(exist_ok=True)
        with open(self._LISTS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load_lists(self):
        """Devuelve {lists: [{id, name}], assignments: {appid: [list_id, ...]}}."""
        return self._load_lists_raw()

    def toggle_list(self, appid, list_id):
        """Agrega o quita un juego de una lista (toggle). Soporta multi-lista."""
        data    = self._load_lists_raw()
        key     = str(int(appid))
        current = list(data["assignments"].get(key, []))
        lid     = str(list_id)
        was_added = lid not in current
        if lid in current:
            current.remove(lid)
        else:
            current.append(lid)
        if current:
            data["assignments"][key] = current
        else:
            data["assignments"].pop(key, None)
        self._save_lists_raw(data)
        if was_added:
            self._record_feedback(appid, +0.6, "added_to_list")
        return {"ok": True, "lists": current}

    def create_list(self, name):
        """Crea una nueva lista. Devuelve el objeto {id, name} creado."""
        import uuid
        data    = self._load_lists_raw()
        new_id  = "l_" + uuid.uuid4().hex[:8]
        new_list = {"id": new_id, "name": str(name)}
        data["lists"].append(new_list)
        self._save_lists_raw(data)
        return new_list

    def rename_list(self, list_id, new_name):
        """Renombra una lista existente."""
        data = self._load_lists_raw()
        for lst in data["lists"]:
            if lst["id"] == str(list_id):
                lst["name"] = str(new_name)
                break
        self._save_lists_raw(data)
        return {"ok": True}

    def delete_list(self, list_id):
        """Elimina una lista y la quita de todos los juegos que la tengan."""
        data    = self._load_lists_raw()
        lid     = str(list_id)
        data["lists"] = [l for l in data["lists"] if l["id"] != lid]
        for key, lids in list(data["assignments"].items()):
            new_lids = [l for l in lids if l != lid]
            if new_lids:
                data["assignments"][key] = new_lids
            else:
                del data["assignments"][key]
        self._save_lists_raw(data)
        return {"ok": True}

    # ── No me interesa ────────────────────────────────────────────
    _NOT_INTERESTED_FILE = DATA_DIR / "not_interested.json"

    def _load_not_interested_raw(self):
        if not self._NOT_INTERESTED_FILE.exists():
            return []
        try:
            with open(self._NOT_INTERESTED_FILE, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_not_interested_raw(self, data):
        DATA_DIR.mkdir(exist_ok=True)
        with open(self._NOT_INTERESTED_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _lookup_game_meta(self, appid):
        aid = int(appid)

        for game in self.load_games():
            if int(game.get("appid", 0)) == aid:
                return {
                    "appid": aid,
                    "name": game.get("name"),
                    "header_image": game.get("header_image"),
                }

        catalog_path = DATA_DIR / "store_catalog.json"
        if catalog_path.exists():
            try:
                with open(catalog_path, encoding="utf-8") as f:
                    catalog = json.load(f)
                for game in catalog:
                    if int(game.get("appid", 0)) == aid:
                        return {
                            "appid": aid,
                            "name": game.get("name"),
                            "header_image": game.get("header_image"),
                        }
            except Exception:
                pass

        return {"appid": aid, "name": None, "header_image": None}

    def _normalize_not_interested_entries(self, items):
        entries = []
        seen: set[int] = set()

        for item in items or []:
            if isinstance(item, dict):
                aid = item.get("appid")
            else:
                aid = item

            try:
                aid = int(aid)
            except Exception:
                continue

            if aid in seen:
                continue
            seen.add(aid)

            meta = self._lookup_game_meta(aid)
            entry = {
                "appid": aid,
                "name": meta.get("name"),
                "header_image": meta.get("header_image"),
            }

            if isinstance(item, dict):
                entry["name"] = item.get("name") or entry["name"]
                entry["header_image"] = item.get("header_image") or entry["header_image"]
                if item.get("marked_at"):
                    entry["marked_at"] = item["marked_at"]

            entry["name"] = entry["name"] or f"Juego #{aid}"
            entries.append(entry)

        return entries

    def load_not_interested(self):
        """Devuelve lista de juegos marcados como 'no me interesa' con metadata básica."""
        entries = self._normalize_not_interested_entries(self._load_not_interested_raw())
        if entries != self._load_not_interested_raw():
            self._save_not_interested_raw(entries)
        return entries

    def load_not_interested_ids(self):
        """Devuelve solo los appids descartados, para filtros y recomendador."""
        return [item["appid"] for item in self.load_not_interested()]

    def mark_not_interested(self, appid, name=None, header_image=None):
        """Agrega un juego a la lista de 'no me interesa' guardando metadata útil."""
        entries = self.load_not_interested()
        aid = int(appid)
        existing = next((item for item in entries if item["appid"] == aid), None)

        if existing is None:
            meta = self._lookup_game_meta(aid)
            entry = {
                "appid": aid,
                "name": name or meta.get("name") or f"Juego #{aid}",
                "header_image": header_image or meta.get("header_image"),
                "marked_at": int(time.time()),
            }
            entries.append(entry)
            existing = entry
        else:
            if name and (existing.get("name", "").startswith("Juego #") or not existing.get("name")):
                existing["name"] = name
            if header_image and not existing.get("header_image"):
                existing["header_image"] = header_image

        self._save_not_interested_raw(entries)
        self._record_feedback(appid, -0.8, "not_interested")
        return {"ok": True, "item": existing}

    def unmark_not_interested(self, appid):
        """Quita un juego de la lista de 'no me interesa'."""
        data = [x for x in self.load_not_interested() if x["appid"] != int(appid)]
        self._save_not_interested_raw(data)
        return {"ok": True}

    # ── DLCs ──────────────────────────────────────────────────────
    def get_owned_dlcs(self, appid):
        """
        Devuelve los DLCs listados para un juego con sus nombres reales.
        Los DLCs no aparecen como entradas separadas en GetOwnedGames, así que
        consultamos la Steam Store API por cada DLC en paralelo.
        """
        import requests
        from concurrent.futures import ThreadPoolExecutor, as_completed

        games  = self.load_games()
        target = next((g for g in games if g["appid"] == int(appid)), None)
        if not target:
            return []
        dlc_appids = target.get("dlc", [])
        if not dlc_appids:
            return []

        def fetch_name(did):
            try:
                resp = requests.get(
                    "https://store.steampowered.com/api/appdetails",
                    params={"appids": did},
                    timeout=6,
                )
                entry = resp.json().get(str(did), {})
                if entry.get("success"):
                    return did, entry["data"].get("name", f"DLC {did}")
            except Exception:
                pass
            return did, f"DLC {did}"

        names: dict[int, str] = {}
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {pool.submit(fetch_name, did): did for did in dlc_appids}
            for future in as_completed(futures):
                did, name = future.result()
                names[did] = name

        return [{"appid": did, "name": names.get(did, f"DLC {did}")} for did in dlc_appids]

    def open_store_page(self, appid):
        """Abre la página de Steam Store del juego en el navegador del sistema."""
        import webbrowser
        webbrowser.open(f"https://store.steampowered.com/app/{appid}")
        self._record_feedback(appid, +0.3, "opened_store")
        return {"ok": True}

    def start_fetch(self):
        """Lanza el scraping de Steam en un hilo secundario y pushea progreso al JS."""
        t = threading.Thread(target=self._do_fetch, daemon=True)
        t.start()
        return {"ok": True}

    def _do_fetch(self):
        def js(expr):
            if window:
                window.evaluate_js(expr)

        try:
            from steam_fetcher import (
                build_game_dataset,
                get_player_summary,
                resolve_steam_credentials,
                save_dataset,
            )

            api_key, steam_id = resolve_steam_credentials()

            profile = get_player_summary(api_key, steam_id)
            player_name = profile.get("personaname", "") if profile else ""
            js(f"window.onFetchProfile && window.onFetchProfile({json.dumps(player_name)})")

            def on_progress(current, total, name):
                js(
                    f"window.onFetchProgress && window.onFetchProgress("
                    f"{current}, {total}, {json.dumps(name)})"
                )

            dataset = build_game_dataset(api_key, steam_id, on_progress=on_progress)
            save_dataset(dataset)
            js("window.onFetchComplete && window.onFetchComplete()")

        except Exception as e:
            js(f"window.onFetchError && window.onFetchError({json.dumps(str(e))})")


# ─── Estado de ventana ────────────────────────────────────────────────────────

def save_window_state():
    try:
        if window is None:
            return
        DATA_DIR.mkdir(exist_ok=True)
        state = {
            "width":  window.width,
            "height": window.height,
            "x":      window.x,
            "y":      window.y,
        }
        with open(WINDOW_STATE_FILE, "w") as f:
            json.dump(state, f)
    except Exception:
        pass


def load_window_state():
    try:
        if WINDOW_STATE_FILE.exists():
            with open(WINDOW_STATE_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {"width": 1280, "height": 800, "x": None, "y": None}


# ─── Ícono ────────────────────────────────────────────────────────────────────

def generate_icon():
    """Genera assets/icon.png con texto 'SR' si no existe."""
    icon_path = ASSETS_DIR / "icon.png"
    if icon_path.exists():
        return
    try:
        from PIL import Image, ImageDraw, ImageFont
        ASSETS_DIR.mkdir(exist_ok=True)
        size = 256
        img  = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Fondo circular azul oscuro
        draw.ellipse([4, 4, size - 4, size - 4], fill=(15, 23, 42, 255))
        draw.ellipse([4, 4, size - 4, size - 4], outline=(59, 130, 246, 255), width=8)

        # Texto "SR"
        try:
            font = ImageFont.truetype("arial.ttf", 96)
        except Exception:
            font = ImageFont.load_default()

        bbox = draw.textbbox((0, 0), "SR", font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x = (size - w) // 2 - bbox[0]
        y = (size - h) // 2 - bbox[1]
        draw.text((x, y), "SR", fill=(96, 165, 250, 255), font=font)

        img.save(icon_path)
        print(f"Ícono generado en {icon_path}")
    except Exception as e:
        print(f"No se pudo generar el ícono: {e}")


# ─── Callbacks de menú ────────────────────────────────────────────────────────

def on_refresh():
    if window:
        window.evaluate_js("window.refreshData && window.refreshData()")


def on_about():
    if window:
        window.evaluate_js(
            "alert('Steam Recommender v1.0\\n\\n"
            "Recomendaciones personalizadas basadas en tu biblioteca de Steam.\\n\\n"
            "github.com/tu-usuario/steam-recommender')"
        )


# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    generate_icon()

    state = load_window_state()
    api   = SteamAPI()

    html_path  = str(UI_DIR / "index.html")
    icon_path  = str(ASSETS_DIR / "icon.png") if (ASSETS_DIR / "icon.png").exists() else None

    # Parámetros de la ventana (omitir x/y si son None para centrar)
    win_kwargs = dict(
        title="Steam Recommender",
        url=html_path,
        js_api=api,
        width=state.get("width", 1280),
        height=state.get("height", 800),
        min_size=(800, 600),
    )
    if state.get("x") is not None:
        win_kwargs["x"] = state["x"]
    if state.get("y") is not None:
        win_kwargs["y"] = state["y"]

    window = webview.create_window(**win_kwargs)
    window.events.closed += save_window_state

    start_kwargs = dict(debug=False)
    if icon_path:
        start_kwargs["icon"] = icon_path

    webview.start(**start_kwargs)


