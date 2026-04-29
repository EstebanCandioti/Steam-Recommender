"""
Steam Data Fetcher
------------------
Obtiene tus juegos, horas jugadas y metadata de la Steam API.

Uso:
    python steam_fetcher.py

Requiere:
    pip install requests
"""

import html
import json
import os
import re
import time

import requests
from pathlib import Path
from dotenv import load_dotenv

from app_logger import get_logger
from app_paths import CONFIG_FILE, DATA_DIR as OUTPUT_DIR, ensure_app_dirs, migrate_legacy_data

load_dotenv()
migrate_legacy_data()
ensure_app_dirs()
LOGGER = get_logger("steam_fetcher")

# ─── Configuración ────────────────────────────────────────────────────────────

STEAM_API_KEY = os.getenv("STEAM_API_KEY")
STEAM_ID      = os.getenv("STEAM_ID")

# ─── Endpoints ────────────────────────────────────────────────────────────────

OWNED_GAMES_URL        = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
RECENTLY_PLAYED_URL    = "https://api.steampowered.com/IPlayerService/GetRecentlyPlayedGames/v1/"
PLAYER_SUMMARY_URL     = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"
RESOLVE_VANITY_URL     = "https://api.steampowered.com/ISteamUser/ResolveVanityURL/v0001/"
PLAYER_ACHIEVEMENTS_URL = "https://api.steampowered.com/ISteamUserStats/GetPlayerAchievements/v1/"
APP_DETAILS_URL   = "https://store.steampowered.com/api/appdetails"
STORE_APP_URL     = "https://store.steampowered.com/app/{appid}/"
STORE_PAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/133.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
STORE_PAGE_COOKIES = {
    "birthtime": "568022401",
    "lastagecheckage": "1-January-1988",
    "wants_mature_content": "1",
    "mature_content": "1",
}
LIBRARY_TAGS_VERSION = 4
BROKEN_TAG_MARKERS = {
    "action",
    "acción",
    "gore",
    "violent",
    "violento",
}

# ─── Rate limits ──────────────────────────────────────────────────────────────

SLEEP_WEB_API    = 0.05   # Web API con key (GetOwnedGames, GetPlayerSummaries, etc.)
SLEEP_STORE_API  = 1.6    # Store API appdetails — comparte pool con store page HTML
SLEEP_STORE_PAGE = 1.6    # Store page HTML — mismo pool que appdetails
SLEEP_REVIEW_API = 3.0    # /appreviews/ — pool separado, más restrictivo
SLEEP_STEAMSPY   = 0.3    # SteamSpy API

# ─── Endpoints adicionales ────────────────────────────────────────────────────

CURATED_APPLIST_URL      = "https://api.steampowered.com/IStoreService/GetAppList/v1/"
FEATURED_CATEGORIES_URL  = "https://store.steampowered.com/api/featuredcategories/"
REVIEW_SUMMARY_URL       = "https://store.steampowered.com/appreviews/{appid}"

CURATED_APPLIST_TTL_DAYS     = 7
FEATURED_CATEGORIES_TTL_HOURS = 6

VALID_REVIEW_SCORES = {
    "Overwhelmingly Positive",
    "Very Positive",
    "Mostly Positive",
    "Positive",
}


# ─── HTTP helper ─────────────────────────────────────────────────────────────

def safe_get(
    url: str,
    params=None,
    headers=None,
    cookies=None,
    max_retries: int = 5,
) -> requests.Response | None:
    """
    Wrapper sobre requests.get que maneja 429 con el header Retry-After.
    Nunca lanza excepción — retorna None si agota los reintentos o falla.
    """
    for attempt in range(max_retries):
        try:
            r = requests.get(url, params=params, headers=headers, cookies=cookies, timeout=15)
        except Exception:
            LOGGER.warning("safe_get: error de red en %s (intento %d)", url, attempt + 1)
            return None

        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", 60))
            print(f"  429 — esperando {wait}s (intento {attempt + 1}/{max_retries})")
            time.sleep(wait)
            continue

        if not r.ok:
            LOGGER.warning("safe_get: HTTP %s para %s", r.status_code, url)
            return None

        return r

    LOGGER.warning("safe_get: agotó reintentos para %s", url)
    return None


# ─── Fetchers ─────────────────────────────────────────────────────────────────

def load_user_config() -> dict:
    if not CONFIG_FILE.exists():
        return {}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        LOGGER.warning("No se pudo leer config.json de usuario", exc_info=True)
        return {}


def resolve_steam_credentials(api_key: str | None = None, steam_id: str | None = None) -> tuple[str, str]:
    """
    Resuelve credenciales desde argumentos explícitos, config del usuario o entorno.
    """
    config = load_user_config()
    final_api_key = api_key or config.get("steam_api_key") or os.getenv("STEAM_API_KEY")
    final_steam_id = steam_id or config.get("steam_id") or os.getenv("STEAM_ID")

    if not final_api_key or not final_steam_id:
        raise ValueError(
            "Faltan credenciales de Steam. Configura tu Steam ID y tu Steam API Key antes de actualizar la biblioteca."
        )

    return str(final_api_key), str(final_steam_id)


def get_owned_games(api_key: str, steam_id: str) -> list[dict]:
    """
    Devuelve la lista de juegos del usuario con horas jugadas.
    Cada entrada tiene: appid, name, playtime_forever (en minutos),
    playtime_2weeks (últimas 2 semanas), img_icon_url.
    """
    print("Obteniendo lista de juegos...")
    params = {
        "key": api_key,
        "steamid": steam_id,
        "include_appinfo": True,
        "include_played_free_games": True,
        "format": "json",
    }
    response = safe_get(OWNED_GAMES_URL, params=params)
    if not response:
        return []

    data = response.json()
    games = data.get("response", {}).get("games", [])
    print(f"  {len(games)} juegos encontrados.")
    return games


def get_recently_played(api_key: str, steam_id: str) -> dict[int, int]:
    """
    Retorna {appid: last_played_timestamp} para los últimos ~50 juegos jugados.
    Falla silenciosamente (perfil privado o error de red → dict vacío).
    """
    try:
        params = {
            "key":     api_key,
            "steamid": steam_id,
            "count":   50,
            "format":  "json",
        }
        response = safe_get(RECENTLY_PLAYED_URL, params=params)
        if not response:
            return {}
        games = response.json().get("response", {}).get("games", [])
        return {g["appid"]: g["last_played"] for g in games if "last_played" in g}
    except Exception:
        return {}


def get_recently_played_games(api_key: str, steam_id: str) -> list[dict]:
    """
    Retorna lista de juegos jugados recientemente (últimos ~50).
    Incluye appid y playtime_2weeks (min).
    """
    try:
        params = {
            "key":     api_key,
            "steamid": steam_id,
            "count":   50,
            "format":  "json",
        }
        response = safe_get(RECENTLY_PLAYED_URL, params=params)
        if not response:
            return []
        return response.json().get("response", {}).get("games", [])
    except Exception:
        return []


def get_player_summary(api_key: str, steam_id: str) -> dict:
    """
    Devuelve información básica del perfil del usuario.
    """
    print("Obteniendo perfil del usuario...")
    params = {
        "key": api_key,
        "steamids": steam_id,
        "format": "json",
    }
    response = safe_get(PLAYER_SUMMARY_URL, params=params)
    if not response:
        return {}

    players = response.json().get("response", {}).get("players", [])
    if players:
        player = players[0]
        print(f"  Usuario: {player.get('personaname', 'Desconocido')}")
        return player
    return {}


def resolve_vanity_url(api_key: str, vanity: str) -> str | None:
    """
    Resuelve vanity URL a SteamID64.
    Retorna None si no se puede resolver.
    """
    try:
        params = {
            "key": api_key,
            "vanityurl": str(vanity).strip(),
            "format": "json",
        }
        response = safe_get(RESOLVE_VANITY_URL, params=params)
        if not response:
            return None
        data = response.json().get("response", {})
        if data.get("success") == 1:
            return str(data.get("steamid"))
        return None
    except Exception:
        return None


def get_player_achievements(api_key: str, steam_id: str, appid: int) -> dict | None:
    """
    Obtiene el progreso de logros del usuario para un juego.

    Retorna:
      {
        "achievements_unlocked": int,
        "achievements_total": int,
        "achievement_ratio": float,
      }

    Devuelve None si falla, no hay logros, el perfil es privado o Steam no
    devuelve una respuesta usable. Nunca lanza excepción.
    """
    try:
        response = safe_get(
            PLAYER_ACHIEVEMENTS_URL,
            params={
                "key": api_key,
                "steamid": steam_id,
                "appid": appid,
                "format": "json",
            },
        )
        if not response:
            return None
        stats = response.json().get("playerstats")
        if not isinstance(stats, dict):
            return None
        if "success" in stats and not stats.get("success"):
            return None

        achievements = stats.get("achievements")
        if not isinstance(achievements, list):
            return None

        unlocked = sum(1 for a in achievements if a.get("achieved") == 1)
        total = len(achievements)
        ratio = (unlocked / total) if total > 0 else 0.0
        return {
            "achievements_unlocked": unlocked,
            "achievements_total": total,
            "achievement_ratio": ratio,
        }
    except Exception:
        LOGGER.warning("Falló get_player_achievements para appid=%s", appid, exc_info=True)
        return None


def get_app_details(appid: int) -> dict:
    """
    Obtiene metadata de un juego desde la Steam Store API:
    géneros, tags, descripción, precio, rating, desarrollador, etc.
    """
    params = {"appids": appid, "l": "spanish", "cc": "us"}
    try:
        response = safe_get(APP_DETAILS_URL, params=params)
        if not response:
            return {}
        data = response.json()

        app_data = data.get(str(appid), {})
        if not app_data.get("success"):
            return {}

        details = app_data.get("data", {})
        return {
            "appid":        appid,
            "name":         details.get("name", ""),
            "type":         details.get("type", ""),
            "is_free":      details.get("is_free", False),
            "short_desc":   details.get("short_description", ""),
            "developers":   details.get("developers", []),
            "publishers":   details.get("publishers", []),
            "genres":       [g["description"] for g in details.get("genres", [])],
            "categories":   [c["description"] for c in details.get("categories", [])],
            "tags":         [g["description"] for g in details.get("genres", [])],
            "price_usd":          details.get("price_overview", {}).get("final", 0) / 100
                                  if details.get("price_overview") else 0.0,
            "price_original_usd": details.get("price_overview", {}).get("initial", 0) / 100
                                  if details.get("price_overview") else 0.0,
            "discount_percent":   details.get("price_overview", {}).get("discount_percent", 0),
            "metacritic":   details.get("metacritic", {}).get("score", None),
            "recommendations": details.get("recommendations", {}).get("total", 0),
            "release_date": details.get("release_date", {}).get("date", ""),
            "header_image": details.get("header_image", ""),
            "platforms":    details.get("platforms", {}),
            "dlc":          details.get("dlc", []),
        }
    except Exception:
        LOGGER.warning("Falló get_app_details para appid=%s", appid, exc_info=True)
        return {}


def sanitize_tags(tags: list[str] | None) -> list[str]:
    """Normaliza tags y elimina basura de UI / age gates / duplicados."""
    cleaned: list[str] = []
    seen: set[str] = set()

    for raw in tags or []:
        tag = html.unescape(str(raw or ""))
        tag = re.sub(r"<[^>]+>", " ", tag)
        tag = re.sub(r"\s+", " ", tag).strip()
        lowered = tag.lower()

        if (
            not tag
            or tag == "+"
            or len(tag) > 60
            or lowered in {"tags", "read more", "see all"}
            or "popular user-defined tags" in lowered
            or "add your own tags" in lowered
            or "sign in" in lowered
            or "review" in lowered
        ):
            continue
        if tag in seen:
            continue
        seen.add(tag)
        cleaned.append(tag)

    return cleaned


def store_tags_look_suspicious(tags: list[str] | None) -> bool:
    """Detecta resultados de parser probablemente contaminados o truncados."""
    cleaned = sanitize_tags(tags)
    if not cleaned:
        return True
    if len(cleaned) <= 2 and all(tag.lower() in BROKEN_TAG_MARKERS for tag in cleaned):
        return True
    return False


def get_store_page_metadata(appid: int) -> dict:
    """
    Extrae tags populares y señal de reseñas desde la página oficial de Steam.

    Retorna:
      {
        "tags": list[str],
        "review_score": float,   # 0-100
        "review_total": int,
      }
    """
    try:
        response = safe_get(
            STORE_APP_URL.format(appid=appid),
            params={"l": "english", "cc": "us"},
            headers=STORE_PAGE_HEADERS,
            cookies=STORE_PAGE_COOKIES,
        )
        if not response:
            return {"tags": [], "review_score": 0.0, "review_total": 0}
        raw_html = response.text

        lowered_html = raw_html.lower()
        if "/agecheck/" in response.url.lower() or "app_agegate" in lowered_html:
            return {"tags": [], "review_score": 0.0, "review_total": 0}

        tags: list[str] = []
        popular_tags_blocks = re.findall(
            r'<div[^>]+class=[\'"][^\'"]*glance_tags[^\'"]*popular_tags[^\'"]*[\'"][^>]*>(.*?)</div>',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        for block in popular_tags_blocks:
            for anchor in re.findall(
                r'(<a\b[^>]*class=[\'"][^\'"]*app_tag[^\'"]*[\'"][^>]*>.*?</a>)',
                block,
                flags=re.IGNORECASE | re.DOTALL,
            ):
                if "add_button" in anchor.lower():
                    continue
                text_match = re.search(r">(.+?)</a>", anchor, flags=re.IGNORECASE | re.DOTALL)
                if text_match:
                    tags.append(text_match.group(1))

        tags = sanitize_tags(tags)

        review_matches: list[tuple[float, int]] = []
        for pct, total in re.findall(
            r'(\d+)% of the ([\d,.,]+) user reviews[^"]*?positive',
            raw_html,
            flags=re.IGNORECASE,
        ):
            try:
                review_matches.append((float(pct), int(re.sub(r"[^\d]", "", total))))
            except Exception:
                continue

        review_score = 0.0
        review_total = 0
        if review_matches:
            review_score, review_total = max(review_matches, key=lambda item: item[1])

        return {
            "tags": tags,
            "review_score": review_score,
            "review_total": review_total,
        }
    except Exception:
        LOGGER.warning("Falló get_store_page_metadata para appid=%s", appid, exc_info=True)
        return {"tags": [], "review_score": 0.0, "review_total": 0}


def get_steamspy_tags(appid: int) -> list[str]:
    """
    SteamSpy tiene los tags más detallados que la Store API.
    API pública, sin key requerida.
    """
    try:
        url = f"https://steamspy.com/api.php?request=appdetails&appid={appid}"
        response = safe_get(url)
        if not response:
            return []
        data = response.json()
        tags = list(data.get("tags", {}).keys())
        return tags
    except Exception:
        LOGGER.warning("Falló get_steamspy_tags para appid=%s", appid, exc_info=True)
        return []


def get_steamspy_data(appid: int) -> dict:
    """
    Obtiene tags y review counts de SteamSpy.
    Retorna {"tags": list[str], "positive": int, "negative": int}.
    API pública, sin key requerida.
    """
    try:
        url = f"https://steamspy.com/api.php?request=appdetails&appid={appid}"
        response = safe_get(url)
        if not response:
            return {"tags": [], "positive": 0, "negative": 0}
        data = response.json()
        return {
            "tags":     list(data.get("tags", {}).keys()),
            "positive": int(data.get("positive", 0)),
            "negative": int(data.get("negative", 0)),
        }
    except Exception:
        LOGGER.warning("Falló get_steamspy_data para appid=%s", appid, exc_info=True)
        return {"tags": [], "positive": 0, "negative": 0}


# ─── Curated app list ────────────────────────────────────────────────────────

def get_curated_app_list(api_key: str) -> set[int]:
    """
    Obtiene la whitelist de ~49k appids curados por Steam (solo juegos, sin DLC/software).
    Usa caché en data/curated_applist.json con TTL de 7 días.
    """
    path = OUTPUT_DIR / "curated_applist.json"

    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if time.time() - cached.get("timestamp", 0) < CURATED_APPLIST_TTL_DAYS * 86400:
                appids = set(cached.get("appids", []))
                print(f"  Curated applist: {len(appids)} appids (caché).")
                return appids
        except Exception:
            pass

    print("  Curated applist: descargando desde IStoreService…")
    resp = safe_get(
        CURATED_APPLIST_URL,
        params={
            "key":              api_key,
            "include_games":    "true",
            "include_dlc":      "false",
            "include_software": "false",
            "include_videos":   "false",
            "include_hardware": "false",
            "max_results":      "50000",
        },
    )
    if not resp:
        LOGGER.warning("get_curated_app_list: no se pudo obtener la lista curada.")
        return set()

    apps   = resp.json().get("response", {}).get("apps", [])
    appids = {int(a["appid"]) for a in apps if "appid" in a}

    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"timestamp": time.time(), "appids": list(appids)}, f)
    except Exception:
        LOGGER.warning("get_curated_app_list: no se pudo guardar caché.", exc_info=True)

    print(f"  Curated applist: {len(appids)} appids guardados.")
    return appids


# ─── Featured categories ──────────────────────────────────────────────────────

def get_featured_categories() -> set[int]:
    """
    Extrae appids de las categorías destacadas de Steam (top_sellers, new_releases,
    coming_soon, specials). Garantía de calidad mínima por parte de Steam.
    Usa caché en data/featured_categories.json con TTL de 6 horas.
    """
    path = OUTPUT_DIR / "featured_categories.json"

    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if time.time() - cached.get("timestamp", 0) < FEATURED_CATEGORIES_TTL_HOURS * 3600:
                appids = set(cached.get("appids", []))
                print(f"  Featured categories: {len(appids)} appids (caché).")
                return appids
        except Exception:
            pass

    print("  Featured categories: descargando…")
    resp = safe_get(
        FEATURED_CATEGORIES_URL,
        params={"l": "english", "cc": "us"},
        headers=STORE_PAGE_HEADERS,
    )
    if not resp:
        LOGGER.warning("get_featured_categories: no se pudo obtener categorías destacadas.")
        return set()

    data   = resp.json()
    appids: set[int] = set()
    for category in ("top_sellers", "new_releases", "coming_soon", "specials"):
        for item in data.get(category, {}).get("items", []):
            aid = item.get("id")
            if aid:
                appids.add(int(aid))

    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"timestamp": time.time(), "appids": list(appids)}, f)
    except Exception:
        LOGGER.warning("get_featured_categories: no se pudo guardar caché.", exc_info=True)

    print(f"  Featured categories: {len(appids)} appids guardados.")
    return appids


# ─── Review summary ───────────────────────────────────────────────────────────

def get_review_summary(appid: int) -> dict:
    """
    Obtiene el resumen de reviews de un juego desde /appreviews/<appid>.
    Retorna {"review_score", "review_score_desc", "total_positive", "total_negative", "total_reviews"}.
    Nunca lanza excepción. Usar SLEEP_REVIEW_API entre llamadas.
    """
    try:
        resp = safe_get(
            REVIEW_SUMMARY_URL.format(appid=appid),
            params={"json": "1", "language": "all", "purchase_type": "all"},
            headers=STORE_PAGE_HEADERS,
        )
        if not resp:
            return {}
        summary = resp.json().get("query_summary", {})
        return {
            "review_score":      int(summary.get("review_score", 0)),
            "review_score_desc": str(summary.get("review_score_desc", "")),
            "total_positive":    int(summary.get("total_positive", 0)),
            "total_negative":    int(summary.get("total_negative", 0)),
            "total_reviews":     int(summary.get("total_reviews", 0)),
        }
    except Exception:
        LOGGER.warning("Falló get_review_summary para appid=%s", appid, exc_info=True)
        return {}


# ─── Pipeline principal ───────────────────────────────────────────────────────

def build_game_dataset(api_key: str, steam_id: str, max_games: int = None, on_progress=None) -> list[dict]:
    """
    Combina la lista de juegos con metadata de cada uno.
    Si ya existe un dataset guardado, solo fetchea los juegos nuevos y
    actualiza las horas jugadas de los existentes (sin hacer requests extra).

    Args:
        max_games:   limita el número de juegos nuevos a procesar (útil para pruebas).
        on_progress: callback(current, total, name) llamado tras procesar cada juego nuevo.

    Returns:
        Lista de dicts completa (existentes + nuevos), ordenada por horas jugadas.
    """
    games = get_owned_games(api_key, steam_id)

    # ── Obtener timestamps de última sesión ───────────────────────────────────
    recently_played = get_recently_played(api_key, steam_id)
    print(f"  {len(recently_played)} juegos con timestamp de última sesión.")

    # ── Cargar dataset existente ───────────────────────────────────────────────
    existing: dict[int, dict] = {}
    if (OUTPUT_DIR / "steam_games.json").exists():
        try:
            with open(OUTPUT_DIR / "steam_games.json", encoding="utf-8") as f:
                for entry in json.load(f):
                    entry["tags"] = sanitize_tags(entry.get("tags"))
                    hours = float(entry.get("playtime_hours", 0) or 0)
                    if hours < 1.5:
                        entry.pop("achievements_unlocked", None)
                        entry.pop("achievements_total", None)
                        entry.pop("achievement_ratio", None)
                    if (
                        entry.get("library_tags_version") != LIBRARY_TAGS_VERSION
                        and "dlc" in entry
                        and entry.get("tags")
                        and entry.get("tag_source") != "steamspy"
                        and not store_tags_look_suspicious(entry.get("tags"))
                    ):
                        # Ya tenemos un resultado sano; evitamos re-migrar toda la biblioteca.
                        entry["library_tags_version"] = LIBRARY_TAGS_VERSION
                    existing[entry["appid"]] = entry
        except Exception:
            LOGGER.warning("No se pudo cargar steam_games.json existente", exc_info=True)
            pass

    # ── Actualizar horas y last_played de juegos ya conocidos (sin request) ────
    for game in games:
        appid = game["appid"]
        if appid in existing:
            playtime_hours = round(game.get("playtime_forever", 0) / 60, 1)
            existing[appid]["playtime_hours"]        = playtime_hours
            existing[appid]["playtime_2weeks_hours"] = round(game.get("playtime_2weeks", 0) / 60, 1)
            if playtime_hours < 1.5:
                existing[appid].pop("achievements_unlocked", None)
                existing[appid].pop("achievements_total", None)
                existing[appid].pop("achievement_ratio", None)
            if appid in recently_played:
                existing[appid]["last_played"] = recently_played[appid]

    # ── Detectar juegos nuevos o sin campo dlc (migración) ────────────────────
    new_appids  = {g["appid"] for g in games if g["appid"] not in existing}
    # Juegos ya conocidos que no tienen el campo dlc (scrapeados antes de que se añadiera)
    stale_appids = set()
    for appid, entry in existing.items():
        tags = sanitize_tags(entry.get("tags"))
        entry["tags"] = tags
        playtime_hours = float(entry.get("playtime_hours", 0) or 0)

        needs_refresh = (
            "dlc" not in entry
            or not tags
            or (playtime_hours >= 1.5 and "achievement_ratio" not in entry)
            or (
                entry.get("library_tags_version") != LIBRARY_TAGS_VERSION
                and (
                    entry.get("tag_source") == "steamspy"
                    or store_tags_look_suspicious(tags)
                )
            )
        )

        if needs_refresh:
            stale_appids.add(appid)

    games_by_appid = {g["appid"]: g for g in games}

    # Construir lista combinada: nuevos primero (por horas), luego los stale
    new_games  = sorted(
        [g for g in games if g["appid"] in new_appids],
        key=lambda g: g.get("playtime_forever", 0), reverse=True
    )
    stale_games = [
        games_by_appid[aid] for aid in stale_appids if aid in games_by_appid
    ]
    all_to_fetch = new_games + stale_games

    if max_games:
        all_to_fetch = all_to_fetch[:max_games]

    total      = len(all_to_fetch)
    new_count  = len([g for g in all_to_fetch if g["appid"] in new_appids])
    stale_count = total - new_count

    if total == 0:
        print("Sin juegos nuevos. Horas actualizadas en dataset existente.")
    else:
        parts = []
        if new_count:   parts.append(f"{new_count} nuevos")
        if stale_count: parts.append(f"{stale_count} a migrar (tags/dlc)")
        print(f"\nJuegos a procesar: {total} ({', '.join(parts)}). Obteniendo detalles...")

    for i, game in enumerate(all_to_fetch, 1):
        appid    = game["appid"]
        name     = game.get("name", f"App {appid}")
        print(f"  [{i}/{total}] {name}", end="\r")
        if on_progress:
            on_progress(i, total, name)

        details = get_app_details(appid)
        page_meta = get_store_page_metadata(appid)
        page_tags = sanitize_tags(page_meta.get("tags", []))
        if store_tags_look_suspicious(page_tags):
            page_tags = []
        steamspy_tags = sanitize_tags(get_steamspy_tags(appid)) if not page_tags else []
        tags = page_tags or steamspy_tags
        playtime_hours = round(game.get("playtime_forever", 0) / 60, 1)
        achievements = None
        if playtime_hours >= 1.5:
            achievements = get_player_achievements(api_key, steam_id, appid) or {
                "achievements_unlocked": 0,
                "achievements_total": 0,
                "achievement_ratio": 0.0,
            }

        existing_entry = existing.get(appid, {})
        next_entry = {
            "appid":                 appid,
            "name":                  details.get("name", "") or name,
            "playtime_hours":        playtime_hours,
            "playtime_2weeks_hours": round(game.get("playtime_2weeks", 0) / 60, 1),
            "genres":                details.get("genres", []) or existing_entry.get("genres", []),
            "categories":            details.get("categories", []) or existing_entry.get("categories", []),
            "tags":                  tags or existing_entry.get("tags", []),
            "tag_source":            "store_page" if page_tags else ("steamspy" if steamspy_tags else existing_entry.get("tag_source", "")),
            "library_tags_version":  LIBRARY_TAGS_VERSION,
            "developers":            details.get("developers", []) or existing_entry.get("developers", []),
            "publishers":            details.get("publishers", []) or existing_entry.get("publishers", []),
            "price_usd":             details.get("price_usd", existing_entry.get("price_usd", 0.0)),
            "is_free":               details.get("is_free", existing_entry.get("is_free", False)),
            "metacritic":            details.get("metacritic"),
            "recommendations":       details.get("recommendations", existing_entry.get("recommendations", 0)),
            "release_date":          details.get("release_date", "") or existing_entry.get("release_date", ""),
            "short_desc":            details.get("short_desc", "") or existing_entry.get("short_desc", ""),
            "header_image":          details.get("header_image", "") or existing_entry.get("header_image", ""),
            "platforms":             details.get("platforms", {}) or existing_entry.get("platforms", {}),
            "dlc":                   details.get("dlc", []),
            "last_played":           recently_played.get(appid, existing_entry.get("last_played")),
        }
        if achievements is not None:
            next_entry.update(achievements)
        existing[appid] = next_entry

        # App details + store page comparten el mismo pool de rate limit.
        time.sleep(SLEEP_STORE_PAGE)

    dataset = sorted(existing.values(), key=lambda g: g.get("playtime_hours", 0), reverse=True)
    print(f"\nDataset completo: {len(dataset)} juegos ({new_count} nuevos, {stale_count} migrados, {len(existing) - total} sin cambios).")
    return dataset


def save_dataset(dataset: list[dict], filename: str = "steam_games.json"):
    """Guarda el dataset en JSON."""
    OUTPUT_DIR.mkdir(exist_ok=True)
    path = OUTPUT_DIR / filename
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dataset, f, ensure_ascii=False, indent=2)
    print(f"Dataset guardado en: {path}")
    return path


def load_dataset(filename: str = "steam_games.json") -> list[dict]:
    """Carga un dataset previamente guardado."""
    path = OUTPUT_DIR / filename
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    api_key, steam_id = resolve_steam_credentials()

    # Obtener perfil
    profile = get_player_summary(api_key, steam_id)

    # Construir dataset completo
    # Usa max_games=10 para una prueba rápida primero
    dataset = build_game_dataset(api_key, steam_id, max_games=None)

    # Guardar
    save_dataset(dataset)

    # Preview de los 5 juegos más jugados
    print("\n── Top 5 juegos más jugados ──────────────────")
    for game in dataset[:5]:
        print(f"  {game['name']:<40} {game['playtime_hours']:>6.1f} hs  |  {', '.join(game['genres'][:2])}")
