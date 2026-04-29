"""
store_fetcher.py
----------------
Obtiene el catálogo de juegos externos para las recomendaciones de "modo comprar".
Guarda el resultado en data/store_catalog.json.

Tres fuentes combinadas:
  1. Steam Featured (ofertas activas)
  2. Steam Search por usertags dominantes del usuario
  3. Novedades populares (últimos 6 meses)

Uso standalone:
    py store_fetcher.py
"""

import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from app_logger import get_logger
from app_paths import DATA_DIR, ensure_app_dirs, migrate_legacy_data

migrate_legacy_data()
ensure_app_dirs()
LOGGER = get_logger("store_fetcher")

# ─── Filtros de calidad ───────────────────────────────────────────────────────

# Géneros que por sí solos indican contenido solo-adultos sin valor de juego
ADULT_ONLY_GENRES: set[str] = {"Hentai", "Sexual Content", "Adult Only"}

# Patrones en el nombre que indican asset flips
ASSET_FLIP_PATTERNS: list[str] = ["Simulator 20", "VR Experience", "Hidden Object"]

# Señales de contenido que no debería entrar al recomendador de compra
NON_GAME_CATEGORIES: set[str] = {"downloadable content", "contenido descargable"}
NON_GAME_NAME_PATTERNS: list[str] = [
    "soundtrack",
    "artbook",
    "fan pack",
    "supporter pack",
    "season pass",
    "starter pack",
    "deluxe pack",
    "ost",
]

# Si el juego no trae tags ni métricas de calidad, exigimos más tracción para confiar.
LOW_CONFIDENCE_RECOMMENDATIONS = 2500
GENRE_SEARCH_COUNT = 40
TOP_SELLERS_COUNT = 40
SPECIALS_COUNT = 40
MORELIKE_PER_SEED = 18
MAX_SEED_GAMES = 8
STORE_CATALOG_VERSION = 4
STORE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/133.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# IDs de tags de Steam para géneros comunes (fallback si no hay usertags)
GENRE_TAG_IDS: dict[str, int] = {
    "RPG":        122,
    "Action":     19,
    "Strategy":   9,
    "Indie":      492,
    "Adventure":  21,
    "Simulation": 599,
    "Racing":     699,
    "Sports":     701,
    "Casual":     597,
    "Puzzle":     1664,
}

TAGDATA_URL = "https://store.steampowered.com/tagdata/"


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _appid_from_logo(logo_url: str) -> int | None:
    m = re.search(r"/apps/(\d+)/", logo_url)
    return int(m.group(1)) if m else None


def _resolve_tag_id(tag_name: str) -> int | None:
    """
    Resuelve nombre de usertag a tagid usando el endpoint de autocomplete.
    Retorna None si no se pudo resolver.
    """
    from steam_fetcher import safe_get
    try:
        resp = safe_get(
            TAGDATA_URL,
            params={"term": str(tag_name), "l": "english", "cc": "us"},
            headers=STORE_HEADERS,
        )
        if not resp:
            return None
        data = resp.json()
        if not isinstance(data, list):
            return None
        for item in data:
            if not isinstance(item, dict):
                continue
            if str(item.get("name", "")).lower() == str(tag_name).lower():
                try:
                    return int(item.get("tagid"))
                except Exception:
                    return None
        try:
            return int(data[0].get("tagid")) if data else None
        except Exception:
            return None
    except Exception:
        LOGGER.warning("Falló _resolve_tag_id para tag=%s", tag_name, exc_info=True)
        return None


# ─── Fase 1: Fuentes de candidatos ───────────────────────────────────────────

def _get_featured(owned_appids: set[int]) -> list[int]:
    """Juegos de Steam Featured que el usuario no tiene."""
    from steam_fetcher import safe_get
    try:
        resp = safe_get(
            "https://store.steampowered.com/api/featured/",
            params={"l": "english", "cc": "us"},
            headers=STORE_HEADERS,
        )
        if not resp:
            return []
        appids = []
        for item in resp.json().get("featured_win", []):
            aid = item.get("id")
            if aid and int(aid) not in owned_appids:
                appids.append(int(aid))
        print(f"  Featured: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Falló _get_featured", exc_info=True)
        print(f"  Featured: error — {e}")
        return []


def _get_by_genre_tag(tag_id: int, genre_name: str, owned_appids: set[int]) -> list[int]:
    """Top juegos por reviews de un género/tag (fallback)."""
    from steam_fetcher import safe_get
    try:
        resp = safe_get(
            "https://store.steampowered.com/search/results/",
            params={
                "sort_by": "Reviews_DESC",
                "filter":  "popularprod",
                "tags":    str(tag_id),
                "json":    "1",
                "count":   str(GENRE_SEARCH_COUNT),
            },
            headers=STORE_HEADERS,
        )
        if not resp:
            return []
        appids = []
        for item in resp.json().get("items", []):
            aid = _appid_from_logo(item.get("logo", ""))
            if aid and aid not in owned_appids:
                appids.append(aid)
        print(f"  Género {genre_name}: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Falló _get_by_genre_tag para género=%s", genre_name, exc_info=True)
        print(f"  Género {genre_name}: error — {e}")
        return []


def _get_by_user_tag(tag_id: int, tag_name: str, owned_appids: set[int]) -> list[int]:
    """Top juegos por reviews para un usertag específico."""
    from steam_fetcher import safe_get
    try:
        resp = safe_get(
            "https://store.steampowered.com/search/results/",
            params={
                "sort_by": "Reviews_DESC",
                "filter":  "popularprod",
                "tags":    str(tag_id),
                "json":    "1",
                "count":   str(GENRE_SEARCH_COUNT),
            },
            headers=STORE_HEADERS,
        )
        if not resp:
            return []
        appids = []
        for item in resp.json().get("items", []):
            aid = _appid_from_logo(item.get("logo", ""))
            if aid and aid not in owned_appids:
                appids.append(aid)
        print(f"  Tag {tag_name}: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Falló _get_by_user_tag para tag=%s", tag_name, exc_info=True)
        print(f"  Tag {tag_name}: error — {e}")
        return []


def _get_more_like_this(seed_appid: int, owned_appids: set[int]) -> list[int]:
    """Scrapea la página oficial 'More Like This' de Steam para un juego semilla."""
    from steam_fetcher import safe_get, SLEEP_STORE_PAGE
    try:
        resp = safe_get(
            f"https://store.steampowered.com/recommended/morelike/app/{seed_appid}/",
            params={"l": "english", "cc": "us"},
            headers=STORE_HEADERS,
        )
        if not resp:
            return []

        appids: list[int] = []
        seen: set[int] = set()
        for match in re.findall(r"/app/(\d+)/", resp.text):
            aid = int(match)
            if aid == seed_appid or aid in owned_appids or aid in seen:
                continue
            seen.add(aid)
            appids.append(aid)
            if len(appids) >= MORELIKE_PER_SEED:
                break

        print(f"  More like {seed_appid}: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Falló _get_more_like_this para seed_appid=%s", seed_appid, exc_info=True)
        print(f"  More like {seed_appid}: error — {e}")
        return []


def _get_top_sellers(owned_appids: set[int]) -> list[int]:
    """Top sellers actuales en Steam."""
    from steam_fetcher import safe_get
    try:
        resp = safe_get(
            "https://store.steampowered.com/search/results/",
            params={
                "filter":  "topsellers",
                "sort_by": "Reviews_DESC",
                "json":    "1",
                "count":   str(TOP_SELLERS_COUNT),
            },
            headers=STORE_HEADERS,
        )
        if not resp:
            return []
        appids = []
        for item in resp.json().get("items", []):
            aid = _appid_from_logo(item.get("logo", ""))
            if aid and aid not in owned_appids:
                appids.append(aid)
        print(f"  Top sellers: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Fallo _get_top_sellers", exc_info=True)
        print(f"  Top sellers: error - {e}")
        return []


def _get_specials(owned_appids: set[int]) -> list[int]:
    """Juegos con descuento activo (specials)."""
    from steam_fetcher import safe_get
    try:
        resp = safe_get(
            "https://store.steampowered.com/search/results/",
            params={
                "specials": "1",
                "sort_by":  "Reviews_DESC",
                "json":     "1",
                "count":    str(SPECIALS_COUNT),
            },
            headers=STORE_HEADERS,
        )
        if not resp:
            return []
        appids = []
        for item in resp.json().get("items", []):
            aid = _appid_from_logo(item.get("logo", ""))
            if aid and aid not in owned_appids:
                appids.append(aid)
        print(f"  Specials: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Fallo _get_specials", exc_info=True)
        print(f"  Specials: error - {e}")
        return []


def _get_new_releases(owned_appids: set[int]) -> list[int]:
    """Novedades populares de los últimos 6 meses."""
    from steam_fetcher import safe_get
    cutoff = datetime.now() - timedelta(days=180)
    try:
        resp = safe_get(
            "https://store.steampowered.com/search/results/",
            params={
                "sort_by": "Released_DESC",
                "filter":  "popularnew",
                "json":    "1",
                "count":   "30",
            },
            headers=STORE_HEADERS,
        )
        if not resp:
            return []
        appids = []
        for item in resp.json().get("items", []):
            release = item.get("release_date", "")
            try:
                if datetime.strptime(release, "%d %b, %Y") < cutoff:
                    continue
            except Exception:
                pass
            aid = _appid_from_logo(item.get("logo", ""))
            if aid and aid not in owned_appids:
                appids.append(aid)
        print(f"  Novedades: {len(appids)} candidatos")
        return appids
    except Exception as e:
        LOGGER.warning("Falló _get_new_releases", exc_info=True)
        print(f"  Novedades: error — {e}")
        return []


# ─── Pipeline principal (cascade de 3 fases) ─────────────────────────────────

def fetch_store_catalog(
    owned_appids: set[int],
    top_genres: list[str],
    top_tags: list[str] | None = None,
    seed_appids: list[int] | None = None,
    seed_core_tags: list[str] | None = None,
    api_key: str | None = None,
    include_top_sellers: bool = False,
    include_specials: bool = False,
    on_progress=None,
) -> list[dict]:
    """
    Cascade formal de 3 fases para obtener el catálogo de compra:

      Fase 1 — Pool amplio: curated_applist + featured_categories +
               Steam Featured + búsqueda por usertags + novedades + More Like This.
      Fase 2 — Filtro de calidad: appdetails + store page + review_score_desc.
      Fase 3 — Scoring: realizado en recommender.py sobre los candidatos filtrados.

    Guarda el resultado en data/store_catalog.json y lo retorna.
    """
    from steam_fetcher import (
        get_app_details,
        get_store_page_metadata,
        get_curated_app_list,
        get_featured_categories,
        get_review_summary,
        SLEEP_STORE_API,
        SLEEP_STORE_PAGE,
        SLEEP_REVIEW_API,
        VALID_REVIEW_SCORES,
    )

    def report(current, total, message):
        if on_progress:
            try:
                on_progress(int(current), int(total), str(message))
            except Exception:
                pass

    # ══════════════════════════════════════════════════════════════════════════
    # FASE 1 — Pool amplio de candidatos
    # ══════════════════════════════════════════════════════════════════════════

    print("── Fase 1: Recolectando candidatos ──────────────────────────────────")

    # Whitelist curada por Steam (filtra DLCs y software antes de llamar a appdetails)
    curated_ids: set[int] = set()
    if api_key:
        report(0, 0, "Descargando lista curada de appids…")
        curated_ids = get_curated_app_list(api_key)

    # Appids destacados activamente por Steam (calidad mínima garantizada)
    report(0, 0, "Descargando categorías destacadas…")
    featured_cat_ids = get_featured_categories()
    print(f"  Featured categories aportaron: {len(featured_cat_ids - owned_appids)} candidatos nuevos")

    report(0, 0, "Recolectando juegos destacados (Featured)…")
    featured_ids = _get_featured(owned_appids)

    top_sellers_ids: list[int] = []
    if include_top_sellers:
        report(0, 0, "Recolectando Top Sellers…")
        top_sellers_ids = _get_top_sellers(owned_appids)

    specials_ids: list[int] = []
    if include_specials:
        report(0, 0, "Recolectando ofertas destacadas…")
        specials_ids = _get_specials(owned_appids)

    usertag_ids: list[int] = []
    for tag in (top_tags or [])[:10]:
        tag_id = _resolve_tag_id(tag)
        if tag_id:
            report(0, 0, f"Buscando juegos populares por tag {tag}…")
            usertag_ids.extend(_get_by_user_tag(tag_id, tag, owned_appids))

    # Fallback a géneros si no se pudo resolver ningún usertag
    genre_ids: list[int] = []
    if not usertag_ids:
        for genre in top_genres[:6]:
            tag_id = GENRE_TAG_IDS.get(genre)
            if tag_id:
                report(0, 0, f"Buscando juegos populares de {genre}…")
                genre_ids.extend(_get_by_genre_tag(tag_id, genre, owned_appids))

    report(0, 0, "Buscando novedades recientes…")
    new_ids = _get_new_releases(owned_appids)

    more_like_ids: list[int] = []
    for seed_appid in (seed_appids or [])[:MAX_SEED_GAMES]:
        report(0, 0, f"Buscando similares a {seed_appid}…")
        more_like_ids.extend(_get_more_like_this(seed_appid, owned_appids))
        time.sleep(SLEEP_STORE_PAGE)

    seed_core_set = {t for t in (seed_core_tags or []) if t}

    # Deduplicar: featured_categories primero (mayor señal de calidad de Steam)
    seen = set(owned_appids)
    similar_candidates: list[int] = []
    discover_candidates: list[int] = []

    for aid in more_like_ids:
        if aid in seen:
            continue
        seen.add(aid)
        similar_candidates.append(aid)

    for aid in (
        list(featured_cat_ids) +
        featured_ids +
        top_sellers_ids +
        specials_ids +
        usertag_ids +
        genre_ids +
        new_ids
    ):
        if aid in seen:
            continue
        seen.add(aid)
        discover_candidates.append(aid)

    total_pool = len(similar_candidates) + len(discover_candidates)
    target_total = min(total_pool, 520) if total_pool else 0
    target_similar = int(target_total * 0.7)
    target_discover = target_total - target_similar

    chosen_similar = similar_candidates[:target_similar] if target_similar else []
    chosen_discover = discover_candidates[:target_discover] if target_discover else []
    if len(chosen_similar) < target_similar:
        needed = target_similar - len(chosen_similar)
        chosen_discover = discover_candidates[:target_discover + needed]
    if len(chosen_discover) < target_discover:
        needed = target_discover - len(chosen_discover)
        chosen_similar = similar_candidates[:target_similar + needed]

    source_map: dict[int, str] = {}
    for aid in chosen_similar:
        source_map[aid] = "similar"
    for aid in chosen_discover:
        if aid not in source_map:
            source_map[aid] = "discover"

    all_candidates: list[int] = list(source_map.keys())

    print(f"\n  Pool similar: {len(similar_candidates)}  Pool discovery: {len(discover_candidates)}")
    print(f"  Selección 70/30: similares={len(chosen_similar)} descubrimiento={len(chosen_discover)}")
    print(f"  Total candidatos únicos en pool: {len(all_candidates)}")

    # ══════════════════════════════════════════════════════════════════════════
    # FASE 2 — Filtros de calidad
    # ══════════════════════════════════════════════════════════════════════════

    print("\n── Fase 2: Aplicando filtros de calidad ─────────────────────────────")
    report(0, len(all_candidates), f"Consultando metadata… 0/{len(all_candidates)}")

    catalog:  list[dict]     = []
    filtered: dict[str, int] = {}
    no_details = 0

    for i, appid in enumerate(all_candidates, 1):
        print(f"  [{i}/{len(all_candidates)}] appid {appid}          ", end="\r")
        report(i - 1, len(all_candidates), f"Consultando metadata… {i - 1}/{len(all_candidates)}")

        # ── Filtro rápido: curated whitelist (O(1), sin request) ──────────
        if curated_ids and appid not in curated_ids:
            filtered["not in curated list"] = filtered.get("not in curated list", 0) + 1
            continue

        # ── App details (request 1) ────────────────────────────────────────
        details = get_app_details(appid)
        time.sleep(SLEEP_STORE_API)

        if not details:
            no_details += 1
            continue

        name         = details.get("name", f"App {appid}")
        content_type = details.get("type", "")
        price_usd    = details.get("price_usd", 0.0)
        is_free      = details.get("is_free", False)
        genres       = details.get("genres", [])
        categories   = details.get("categories", [])
        metacritic   = details.get("metacritic")
        steam_recs   = details.get("recommendations", 0)

        # ── Filtros baratos sobre appdetails (sin requests extra) ──────────
        if content_type and content_type != "game":
            filtered["non-game type"] = filtered.get("non-game type", 0) + 1
            continue

        category_markers = {str(c).lower() for c in categories}
        if category_markers & NON_GAME_CATEGORIES:
            filtered["dlc / extra content"] = filtered.get("dlc / extra content", 0) + 1
            continue

        if any(p in name.lower() for p in NON_GAME_NAME_PATTERNS):
            filtered["bonus / pack content"] = filtered.get("bonus / pack content", 0) + 1
            continue

        if steam_recs < 500:
            filtered["recommendations < 500"] = filtered.get("recommendations < 500", 0) + 1
            continue

        if price_usd > 0 and price_usd < 2.0 and not is_free:
            filtered["price < $2 (non-free)"] = filtered.get("price < $2 (non-free)", 0) + 1
            continue

        genre_set = set(genres)
        if genre_set and genre_set.issubset(ADULT_ONLY_GENRES):
            filtered["adult-only genres"] = filtered.get("adult-only genres", 0) + 1
            continue

        if any(p.lower() in name.lower() for p in ASSET_FLIP_PATTERNS):
            filtered["asset flip pattern"] = filtered.get("asset flip pattern", 0) + 1
            continue

        # ── Store page: tags + review_score numérico (request 2) ──────────
        page_meta    = get_store_page_metadata(appid)
        time.sleep(SLEEP_STORE_PAGE)

        page_tags    = page_meta.get("tags", [])
        review_score = float(page_meta.get("review_score", 0.0) or 0.0)
        review_total = int(page_meta.get("review_total", 0) or 0)

        if seed_core_set:
            core_tags = page_tags[:5] if page_tags else []
            if not set(core_tags) & seed_core_set:
                filtered["no core tag overlap"] = filtered.get("no core tag overlap", 0) + 1
                continue

        if review_total >= 100 and review_score < 70:
            filtered["review_score < 70"] = filtered.get("review_score < 70", 0) + 1
            continue

        # ── Review summary: review_score_desc (request 3, pool separado) ──
        review_score_desc = ""
        total_positive    = 0
        total_negative    = 0
        total_reviews     = review_total  # fallback al dato de store page

        rev = get_review_summary(appid)
        time.sleep(SLEEP_REVIEW_API)

        if rev:
            review_score_desc = rev.get("review_score_desc", "")
            total_positive    = rev.get("total_positive", 0)
            total_negative    = rev.get("total_negative", 0)
            total_reviews     = rev.get("total_reviews", total_reviews)
            # Filtro por descripción de score (más semántico que el número)
            if total_reviews >= 10 and review_score_desc and review_score_desc not in VALID_REVIEW_SCORES:
                filtered["review_score_desc invalid"] = filtered.get("review_score_desc invalid", 0) + 1
                continue

        if not page_tags and metacritic is None and review_score <= 0 and steam_recs < LOW_CONFIDENCE_RECOMMENDATIONS:
            filtered["low-confidence metadata"] = filtered.get("low-confidence metadata", 0) + 1
            continue

        # ── Candidato aprobado — agregar al catálogo ───────────────────────
        catalog.append({
            "appid":              appid,
            "name":               name,
            "genres":             genres,
            "categories":         categories,
            "tags":               page_tags,
            "tag_source":         "store_page",
            "tag_parser_version": STORE_CATALOG_VERSION,
            "in_curated_list":    bool(curated_ids) and appid in curated_ids,
            "developers":         details.get("developers", []),
            "publishers":         details.get("publishers", []),
            "price_usd":          price_usd,
            "price_original_usd": details.get("price_original_usd", 0.0),
            "discount_pct":       details.get("discount_percent", 0),
            "is_free":            is_free,
            "metacritic":         metacritic,
            "recommendations":    steam_recs,
            "review_score":       review_score,
            "review_score_desc":  review_score_desc,
            "review_total":       total_reviews,
            "total_positive":     total_positive,
            "total_negative":     total_negative,
            "content_type":       content_type,
            "release_date":       details.get("release_date", ""),
            "short_desc":         details.get("short_desc", ""),
            "header_image":       details.get("header_image", ""),
            "platforms":          details.get("platforms", {}),
        })
        report(i, len(all_candidates), f"Procesado {i}/{len(all_candidates)}: {name}")

    # ── Log de filtros ────────────────────────────────────────────────────────
    total_in  = len(all_candidates)
    total_out = len(catalog)
    print(f"\n{'─' * 50}")
    print(f"Candidatos en pool    : {total_in}")
    print(f"Sin datos (Steam API) : {no_details}")
    if filtered:
        print("Filtrados por calidad :")
        for reason, count in sorted(filtered.items(), key=lambda x: -x[1]):
            print(f"  {reason:<35}: {count}")
    print(f"Guardados en catálogo : {total_out}")

    # ══════════════════════════════════════════════════════════════════════════
    # FASE 3 — Scoring (delegado a recommender.py)
    # ══════════════════════════════════════════════════════════════════════════
    # El scoring se realiza en recommend(..., mode="comprar") usando el catálogo
    # filtrado. Aquí solo guardamos los candidatos aprobados.

    DATA_DIR.mkdir(exist_ok=True)
    out_path = DATA_DIR / "store_catalog.json"
    report(total_in, total_in, "Guardando catálogo actualizado…")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False, indent=2)

    print(f"Archivo guardado      : {out_path}")
    return catalog


# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from steam_fetcher import load_dataset

    games = load_dataset()
    if not games:
        print("No se encontró data/steam_games.json. Ejecutá primero: py steam_fetcher.py")
        raise SystemExit(1)

    owned_appids = {g["appid"] for g in games}

    # Top géneros por horas jugadas (fallback)
    genre_hours: dict[str, float] = {}
    for g in games:
        hrs = g.get("playtime_hours", 0)
        for genre in g.get("genres", []):
            genre_hours[genre] = genre_hours.get(genre, 0) + hrs

    top_genres = sorted(genre_hours, key=lambda g: genre_hours[g], reverse=True)[:6]
    print(f"Top géneros del usuario: {top_genres}\n")

    # Top usertags por horas jugadas (prioridad)
    noisy_tags = {
        "Singleplayer", "Multiplayer", "2D", "3D", "Indie", "Casual",
        "Action", "Adventure", "RPG", "Strategy", "Simulation",
        "Free to Play", "Early Access", "Acceso anticipado",
        "Un jugador", "Multijugador", "Acción", "Aventura",
    }
    tag_hours: dict[str, float] = {}
    for g in games:
        hrs = float(g.get("playtime_hours", 0) or 0)
        for tag in g.get("tags", []) or []:
            if tag in noisy_tags:
                continue
            tag_hours[tag] = tag_hours.get(tag, 0.0) + hrs
    top_tags = [
        tag for tag, _ in sorted(
            tag_hours.items(),
            key=lambda item: (-item[1], item[0].lower()),
        )[:10]
    ]
    print(f"Top tags del usuario: {top_tags}\n")

    seed_candidates: list[tuple[float, int]] = []
    for g in games:
        hrs = float(g.get("playtime_hours", 0) or 0)
        if hrs < 5:
            continue
        recent = float(g.get("playtime_2weeks_hours", 0) or 0)
        metacritic = float(g.get("metacritic", 0) or 0)
        seed_score = hrs + recent * 8 + metacritic / 10
        seed_candidates.append((seed_score, int(g["appid"])))
    seed_candidates.sort(reverse=True)
    seed_appids = [appid for _, appid in seed_candidates[:MAX_SEED_GAMES]]
    seed_core_tags: set[str] = set()
    seed_set = set(seed_appids)
    for g in games:
        if g.get("appid") not in seed_set:
            continue
        tags = g.get("tags") or []
        for tag in tags[:5]:
            if tag:
                seed_core_tags.add(tag)

    from steam_fetcher import resolve_steam_credentials
    try:
        api_key, _ = resolve_steam_credentials()
    except ValueError:
        api_key = None

    fetch_store_catalog(
        owned_appids,
        top_genres,
        top_tags=top_tags,
        seed_appids=seed_appids,
        seed_core_tags=sorted(seed_core_tags),
        api_key=api_key,
    )
