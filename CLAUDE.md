# Steam Recommender — Contexto del proyecto

## Qué es este proyecto

Aplicación de escritorio local que combina web scraping de la Steam API con un algoritmo de recomendación de juegos. El usuario conecta su cuenta de Steam, la app descarga su biblioteca con metadata completa, y genera recomendaciones personalizadas basadas en sus hábitos de juego.

La interfaz corre como app nativa usando `pywebview` (ventana de escritorio con HTML/CSS/JS adentro). No es una web app, no necesita servidor, todo corre localmente.

---

## Stack tecnológico

| Capa | Tecnología |
|---|---|
| Lenguaje principal | Python 3.14 (via `py` launcher) |
| Ventana de escritorio | `pywebview` 6.1 |
| UI (frontend) | HTML + CSS + JS vanilla (sin frameworks) |
| Datos Steam | Steam Web API + Steam Store API + IStoreService + HTML scraping + SteamSpy (fallback biblioteca) |
| HTTP | `requests` |
| Variables de entorno | `python-dotenv` + archivo `.env` |
| Álgebra vectorial | `numpy` |
| Datos locales | JSON (archivos en `/data`) |
| Íconos | `Pillow` (genera `assets/icon.png` automáticamente) |
| Empaquetado (futuro) | PyInstaller |

---

## Estructura del proyecto

```
steam-recommender/
├── CLAUDE.md                  # este archivo
├── .env                       # API key y Steam ID (nunca commitear)
├── app_paths.py               # rutas centralizadas (dev vs frozen) ✅
├── main.py                    # entry point — abre la ventana pywebview ✅
├── steam_fetcher.py           # módulo de Steam API + scraping de store pages ✅
├── store_fetcher.py           # catálogo de tienda Steam con filtros de calidad ✅
├── recommender.py             # algoritmo de recomendación ✅
├── setup.py                   # crea acceso directo en escritorio ✅
├── requirements.txt           # dependencias ✅
├── assets/
│   └── icon.png               # generado automáticamente por main.py con PIL
├── ui/
│   └── index.html             # dashboard completo (HTML/CSS/JS inline) ✅
└── data/                      # generado en runtime, no commitear
    ├── steam_games.json       # biblioteca del usuario con metadata
    ├── store_catalog.json     # catálogo de la tienda (auto-generado al buscar recomendaciones)
    ├── curated_applist.json   # IStoreService/GetAppList/v1 — ~49k appids curados (TTL 7 días)
    ├── featured_categories.json # featuredcategories API — juegos destacados por Steam (TTL 6h)
    ├── ratings.json           # ratings y comentarios del usuario
    ├── recomm_profile.json    # perfil de recomendación guardado por el usuario
    ├── feedback_profile.json  # feedback implícito acumulado (tag_adjustments + game_signals)
    ├── lists.json             # listas personalizadas del usuario
    ├── not_interested.json    # juegos descartados de recomendaciones
    ├── hidden_games.json      # juegos ocultos en biblioteca
    ├── config.json            # Steam ID + API Key guardados por la UI de onboarding
    └── window_state.json      # posición y tamaño de la ventana
```

---

## Estado actual del proyecto

- [x] `app_paths.py` — rutas centralizadas para dev y frozen (PyInstaller), migración de datos
- [x] `steam_fetcher.py` — scraping Steam API + store page HTML para tags, incremental, achievements, age-gate bypass
- [x] `store_fetcher.py` — catálogo de tienda con 4 fuentes + filtros de calidad extendidos
- [x] `recommender.py` — algoritmo completo con decay temporal, logros, feedback implícito, 3-layer profile, reason text
- [x] `main.py` — ventana pywebview, API Python→JS, onboarding de credenciales, feedback hooks, profile stats
- [x] `ui/index.html` — dashboard completo (biblioteca, recomendaciones, estadísticas, detalle + rating, listas, selector de perfil + sliders)
- [x] `setup.py` — acceso directo en escritorio (Windows/macOS/Linux)
- [x] `requirements.txt` — dependencias actualizadas
- [x] `.env` — credenciales configuradas
- [x] `safe_get()` con Retry-After — reemplazar todos los requests.get() directos
- [x] Constantes de rate limit (`SLEEP_WEB_API`, `SLEEP_STORE_API`, etc.) — reemplazar time.sleep() hardcodeados
- [x] `get_curated_app_list()` — IStoreService/GetAppList/v1 como whitelist de appids
- [x] `get_featured_categories()` — featuredcategories como fuente adicional de candidatos
- [x] `get_review_summary()` — /appreviews/ para review_score_desc como filtro de calidad
- [x] Filtro por `review_score_desc` en `VALID_REVIEW_SCORES` en store_fetcher
- [x] Cascade formal — 3 fases explícitas en store_fetcher
- [x] NDCG como métrica de evaluación offline en recommender.py standalone
- [x] Sub-perfiles por contexto — detección automática + badge informativo en UI
- [ ] Empaquetado con PyInstaller (fase final)

---

## Módulos implementados

### `app_paths.py` ✅

Resuelve rutas de la aplicación y datos del usuario para dev y modo empaquetado (frozen).

```python
APP_NAME = "Steam Recommender"

# En frozen (PyInstaller): Path(sys.executable).parent
# En dev: Path(__file__).parent
BASE_DIR: Path

# En frozen: %LOCALAPPDATA%/Steam Recommender (o %APPDATA% como fallback)
# En dev: BASE_DIR
# Overrideable con variable de entorno SR_USER_DIR
USER_ROOT: Path

DATA_DIR    = USER_ROOT / "data"
CONFIG_FILE = USER_ROOT / "config.json"
LEGACY_DATA_DIR = BASE_DIR / "data"
```

Funciones:
- `ensure_app_dirs()` — crea `USER_ROOT` y `DATA_DIR` si no existen
- `migrate_legacy_data()` — copia datos del esquema viejo (junto al exe) a la carpeta de usuario si son diferentes; best-effort, no sobrescribe archivos existentes

Todos los módulos llaman `migrate_legacy_data()` y `ensure_app_dirs()` al importarse.

---

### `steam_fetcher.py` ✅

Lee credenciales desde `config.json` vía `resolve_steam_credentials()`, con fallback a `.env`.

Constantes importantes:
- `LIBRARY_TAGS_VERSION = 4` — al cambiar, fuerza re-scraping de entradas con tags problemáticos
- `STORE_PAGE_COOKIES` — bypass de age-gate de Steam: `birthtime`, `lastagecheckage`, `wants_mature_content`, `mature_content`
- `BROKEN_TAG_MARKERS = {"action", "acción", "gore", "violent", "violento"}` — tags que indican un resultado de parser contaminado

Endpoints:
```python
OWNED_GAMES_URL         = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
RECENTLY_PLAYED_URL     = "https://api.steampowered.com/IPlayerService/GetRecentlyPlayedGames/v1/"
PLAYER_SUMMARY_URL      = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"
PLAYER_ACHIEVEMENTS_URL = "https://api.steampowered.com/ISteamUserStats/GetPlayerAchievements/v1/"
APP_DETAILS_URL         = "https://store.steampowered.com/api/appdetails"
STORE_APP_URL           = "https://store.steampowered.com/app/{appid}/"
```

Funciones principales:
- `load_user_config()` — lee `CONFIG_FILE`; retorna `{}` si no existe
- `resolve_steam_credentials(api_key=None, steam_id=None)` — cadena: args → `config.json` → `.env`; lanza `ValueError` solo si nada encontrado
- `get_owned_games(api_key, steam_id)` — lista de juegos + horas jugadas
- `get_recently_played(api_key, steam_id)` → `{appid: last_played_timestamp}` — falla silenciosamente
- `get_player_summary(api_key, steam_id)` — info del perfil
- `get_player_achievements(api_key, steam_id, appid)` → `{"achievements_unlocked", "achievements_total", "achievement_ratio"}` o `None`; nunca lanza excepción
- `get_app_details(appid)` → géneros, precio, metacritic, categorías, DLCs
- `sanitize_tags(tags)` — html.unescape, elimina HTML, deduplication, filtra ruido de UI ("popular user-defined tags", "sign in", "review", etc.)
- `store_tags_look_suspicious(tags)` → `True` si vacío o solo contiene `BROKEN_TAG_MARKERS`
- `get_store_page_metadata(appid)` → **fuente primaria de tags**: scraping HTML de `/app/<id>/`; usa `STORE_PAGE_COOKIES` para bypass de age-gate; detecta redirección a `/agecheck/` o `app_agegate` en HTML y retorna vacío; extrae bloque `glance_tags popular_tags`, parsea anchors `.app_tag`; llama `sanitize_tags()`; retorna `{"tags": list[str], "review_score": float, "review_total": int}`
- `get_steamspy_tags(appid)` → tags de SteamSpy. **Solo fallback** si `get_store_page_metadata()` no devuelve tags
- `get_steamspy_data(appid)` → `{"tags": list[str], "positive": int, "negative": int}` — disponible pero no usado en pipeline principal
- `build_game_dataset(api_key, steam_id, max_games, on_progress)` → pipeline completo **incremental**
- `save_dataset(dataset)` / `load_dataset()` → persistencia JSON

#### Pipeline incremental de `build_game_dataset()`

1. `get_owned_games()` + `get_recently_played()` para timestamps de última sesión
2. Carga `steam_games.json` existente; sanitiza tags en memoria; borra campos de achievement para juegos con < 1.5h
3. **Actualiza horas + last_played** de juegos ya conocidos sin requests adicionales
4. **Smart stale detection** — un juego se marca stale si:
   - No tiene campo `dlc` (migración de versiones viejas)
   - No tiene tags después de sanitizar
   - Tiene `playtime_hours >= 1.5` pero no tiene `achievement_ratio`
   - `library_tags_version != LIBRARY_TAGS_VERSION` Y (`tag_source == "steamspy"` O `store_tags_look_suspicious`)
   - **Si tiene tags limpios de store_page**, se hace bump de `library_tags_version` en-place sin re-fetch (evita re-migrar biblioteca completa)
5. Por cada juego nuevo o stale:
   1. `get_app_details(appid)`
   2. `get_store_page_metadata(appid)` → tags (fuente primaria)
   3. Si tags vacíos → `get_steamspy_tags(appid)` (fallback)
   4. `get_player_achievements(appid)` si `playtime_hours >= 1.5`
   5. `time.sleep(1.6)` siempre (rate limit)
6. `save_dataset()` ordena por horas jugadas

Schema de cada juego en `steam_games.json`:
```json
{
  "appid": 1091500,
  "name": "Cyberpunk 2077",
  "playtime_hours": 87.3,
  "playtime_2weeks_hours": 4.5,
  "last_played": 1710000000,
  "genres": ["RPG", "Action"],
  "categories": ["Single-player", "Steam Achievements"],
  "tags": ["Open World", "RPG", "Cyberpunk", "Story Rich"],
  "tag_source": "store_page",
  "library_tags_version": 4,
  "developers": ["CD PROJEKT RED"],
  "publishers": ["CD PROJEKT RED"],
  "price_usd": 59.99,
  "price_original_usd": 59.99,
  "discount_percent": 0,
  "is_free": false,
  "metacritic": 86,
  "recommendations": 523000,
  "release_date": "10 Dec, 2020",
  "short_desc": "...",
  "header_image": "https://cdn.akamai.steamstatic.com/steam/apps/1091500/header.jpg",
  "platforms": {"windows": true, "mac": false, "linux": false},
  "dlc": [1014800, 1341130],
  "achievements_unlocked": 42,
  "achievements_total": 50,
  "achievement_ratio": 0.84
}
```

> `achievement_ratio` solo existe para juegos con `playtime_hours >= 1.5`.
> `last_played` es un Unix timestamp de `GetRecentlyPlayedGames`; solo presente si el juego apareció en el historial reciente.

---

### `store_fetcher.py` ✅

Obtiene el catálogo de juegos externos para las recomendaciones de "modo comprar".
Guarda el resultado en `data/store_catalog.json`. No requiere API key.

**No es necesario ejecutarlo manualmente.** `main.py` lo invoca automáticamente al presionar "Buscar recomendaciones" en modo comprar, si el catálogo no existe, tiene más de 24 horas, o no pasa la verificación de calidad de versión.

#### Cuatro fuentes combinadas

1. **Steam Featured** — `GET https://store.steampowered.com/api/featured/` → parsear `featured_win`
2. **Steam Search por género** — top 6 géneros del usuario por horas → hasta 40 resultados por género (`sort_by=Reviews_DESC&filter=popularprod`)
3. **Novedades recientes** — `filter=popularnew` filtrado a últimos 180 días (30 resultados)
4. **More Like This** — scrapea `/recommended/morelike/app/<seed>/` para los top 8 juegos seed del usuario → hasta 18 similares por seed

#### Nuevas fuentes adicionales (post-junio 2025)

5. **IStoreService/GetAppList/v1** — pool base de ~49k appids curados por Steam:
   ```
   GET https://api.steampowered.com/IStoreService/GetAppList/v1/
   Params: key, include_games=true, include_dlc=false,
           include_software=false, include_videos=false,
           include_hardware=false, max_results=50000
   ```
   Guardado en `data/curated_applist.json` como set de appids. TTL 7 días.
   Usar como whitelist — si un appid no está en esta lista, probablemente es DLC o software.

6. **Featured Categories** — juegos destacados activamente por Steam:
   ```
   GET https://store.steampowered.com/api/featuredcategories/
   ```
   Parsear: `top_sellers`, `new_releases`, `coming_soon`, `specials`.
   Extraer appids de cada categoría → agregarlos al pool de candidatos.
   Garantía de calidad mínima por parte de Steam.
   Guardado en `data/featured_categories.json`. TTL 6 horas.

7. **Review Summary** — señal de calidad más detallada que `appdetails`:
   ```
   GET https://store.steampowered.com/appreviews/<appid>
   Params: json=1, language=all, purchase_type=all
   ```
   Retorna `review_score`, `review_score_desc`, `total_positive`, `total_negative`, `total_reviews`.
   Usar `review_score_desc` como filtro primario en lugar del número:
   ```python
   VALID_REVIEW_SCORES = {
       "Overwhelmingly Positive", "Very Positive",
       "Mostly Positive", "Positive"
   }
   # Excluir: Mixed, Mostly Negative, Negative, Overwhelmingly Negative
   ```
   Rate limit propio: usar `SLEEP_REVIEW_API = 3.0`.

Los seed games se seleccionan en `main.py._build_store_fetch_inputs()` por: `seed_score = horas + horas_2sem*8 + metacritic/10 + rating*25` (juegos con ≥5h, sin ratings negativos).

IDs de tags: `RPG=122, Action=19, Strategy=9, Indie=492, Adventure=21, Simulation=599, Racing=699, Sports=701, Casual=597, Puzzle=1664`

#### Filtros de calidad (en orden de evaluación)

| Condición | Razón |
|---|---|
| appid no está en `curated_applist.json` | No es un juego real según IStoreService |
| `content_type != "game"` | Software, video, etc. |
| Categorías contienen `"downloadable content"` | DLC/contenido descargable |
| Nombre contiene `"soundtrack"`, `"artbook"`, `"fan pack"`, `"supporter pack"`, `"season pass"`, `"starter pack"`, `"deluxe pack"`, `"ost"` | Bonus / packs |
| `recommendations < 500` | Muy poco conocido |
| `price_usd > 0 && price_usd < 2.0` y no es free | Asset flip barato |
| Géneros = solo `{"Hentai", "Sexual Content", "Adult Only"}` | Solo-adultos |
| Nombre contiene `"Simulator 20"`, `"VR Experience"`, `"Hidden Object"` | Asset flip patterns |
| `review_score_desc` no está en `VALID_REVIEW_SCORES` (si hay suficientes reviews) | Mal valorado por la comunidad |
| `review_total >= 100 && review_score < 70` | Mal valorado (datos suficientes de store page) |
| Sin tags + sin metacritic + sin review_score + `recommendations < 5000` | Metadata débil = baja confianza |

Los filtros baratos (Steam API y curated list) se aplican **antes** de llamar a `get_store_page_metadata()` para minimizar requests. El filtro de `review_score_desc` se aplica después de obtener el review summary, que tiene su propio sleep (`SLEEP_REVIEW_API`).

#### Schema de `store_catalog.json`

Igual a `steam_games.json` más campos adicionales:
```json
{
  "discount_pct": 30,
  "price_original_usd": 59.99,
  "review_score": 87.5,
  "review_score_desc": "Very Positive",
  "review_total": 12543,
  "total_positive": 11200,
  "total_negative": 1343,
  "content_type": "game",
  "tag_source": "store_page",
  "tag_parser_version": 2,
  "tags": ["Open World", "RPG", "Action"],
  "in_curated_list": true
}
```

Constantes:
- `STORE_CATALOG_VERSION = 3` — al cambiar, incrementar también `STORE_CATALOG_TAG_PARSER_VERSION` en `main.py`
- `LOW_CONFIDENCE_RECOMMENDATIONS = 5000`
- `GENRE_SEARCH_COUNT = 40`
- `MORELIKE_PER_SEED = 18`
- `MAX_SEED_GAMES = 8`
- `CURATED_APPLIST_TTL_DAYS = 7`
- `FEATURED_CATEGORIES_TTL_HOURS = 6`
- `VALID_REVIEW_SCORES = {"Overwhelmingly Positive", "Very Positive", "Mostly Positive", "Positive"}`

---

### `recommender.py` ✅

Algoritmo de recomendación en dos modos. Ejecutable standalone: `py recommender.py` imprime top 10 en consola.

**Retorno:** ambos modos devuelven `{"results": list[dict], "meta": dict}`.

#### Constantes

```python
ACHIEVEMENT_BOOST_K      = 0.35   # amplificación máxima por completion rate de logros
PROFILE_WEIGHTS          = {"base": 0.50, "ratings": 0.30, "feedback": 0.20}
SUPPRESSED_TAG_THRESHOLD = -0.4   # tags bajo este valor se consideran "suprimidos"
SUPPRESSED_TAG_PENALTY   = 0.5    # multiplicador cuando un candidato tiene tag suprimido
_SECONDS_PER_MONTH       = 2_629_800

PURCHASE_POPULARITY_BONUS_WEIGHT = 0.05
PURCHASE_DISCOUNT_BONUS_MAX      = 0.05
PURCHASE_VARIETY_PENALTY         = 0.85
PURCHASE_MIN_AFFINITY            = 0.18
DISLIKED_LABEL_MAX_SCORE         = 0.58
DISLIKED_LABEL_MIN_SUPPORT       = 2
DISLIKED_LABEL_PENALTY_WEIGHT    = 0.30
IGNORED_LABEL_PENALTY_WEIGHT     = 0.35
```

#### Perfiles de pesos

| Perfil | clave | W1 (afinidad) | W2 (rating) | W3 (calidad) | W4 (tendencia) |
|---|---|---|---|---|---|
| Equilibrado | `balanced` | 0.40 | 0.30 | 0.15 | 0.15 |
| Algo relajante | `relax` | 0.50 | 0.35 | 0.05 | 0.10 |
| Sorpréndeme | `explore` | 0.15 | 0.10 | 0.25 | 0.50 |
| Mejor valor | `value` | 0.35 | 0.30 | 0.20 | 0.15 |

#### Helpers de etiquetas

```python
def _labels(game: dict) -> list[str]:
    """Tags si existen, si no genres."""

def _informative_labels(game: dict) -> list[str]:
    """Filtra GENERIC_RATING_LABELS de _labels(). Usado para ratings y penalizaciones."""
```

`GENERIC_RATING_LABELS` incluye etiquetas genéricas como `Singleplayer`, `Multiplayer`, `Indie`, `Action`, `Adventure`, `RPG`, `Strategy`, `Simulation`, `Casual`, `Free to Play`, `2D`, `3D`, `Open World`, `Story Rich`, `Atmospheric`, `Co-op`, `Online Co-Op`, `Early Access`, `Great Soundtrack`, `Third Person`, `First-Person`, y también etiquetas de input device (`Controller`, `Mouse only`, `Keyboard Only`, `Touch-Friendly`) y remote play (`Split Screen`, `Local Multiplayer`, `Local Co-Op`, `Remote Play Together`, `Remote Play on Phone/Tablet/TV`, `Family Friendly`, `Linear`).

#### Perfil del usuario — 3 capas

**1. `build_user_profile_with_decay(games, half_life_months=12.0, use_achievement_boost=True)`**

```python
# compute_decay_weight(game, half_life_months):
# Prioridad:
#   1. playtime_2weeks_hours > 0 → boost: min(1.0 + recent/total, 2.5)
#   2. last_played timestamp    → exp(-λ * seconds_ago)
#   3. estimación por horas     → exp(-λ * months_assumed * SECONDS_PER_MONTH)
#      (>100h → 18 meses, >20h → 24 meses, resto → 30 meses)

effective = hours * decay_weight * (1 + achievement_ratio * ACHIEVEMENT_BOOST_K)
# Tags con peso < 1% del máximo se descartan como ruido
```

Retorna `{tag: float}` normalizado 0–1.

**2. `build_ratings_profile(games, ratings)`**

Mapeo: `1→-1.0, 2→-0.5, 3→0.0 (neutro, ignorado), 4→+0.6, 5→+1.0`

Ajuste proporcional con saturación: `confidence = 0.3 + abs(signal) * 0.7`; `delta = signal * confidence * (1 - abs(current) * 0.3)`. Normalizado por máximo absoluto. Retorna `{tag: float}` en `[-1.0, +1.0]`.

**3. `build_effective_profile(games, ratings, feedback_adjustments, half_life_months=12.0, profile_weights=None)`**

```python
val = base_profile[tag]    * 0.50 +
      ratings_profile[tag] * 0.30 +
      feedback_adj[tag]    * 0.20
```

Tags con `|val| < 0.02` se descartan como ruido. Tags con `val <= SUPPRESSED_TAG_THRESHOLD` quedan con valor negativo → `get_suppressed_tags()` los detecta para penalizar candidatos.

#### Feedback implícito

```python
# feedback_profile.json
{
  "tag_adjustments": {tag: float(-1..1)},
  "game_signals": {appid: {"signal": float, "reason": str, "timestamp": "YYYY-MM-DD"}},
  "version": 1
}

# Señales registradas en main.py._record_feedback()
save_rating(★4-5)     → signal +1.0  reason "rating_high"
save_rating(★1-2)     → signal -0.7  reason "rating_low"
mark_not_interested() → signal -0.8  reason "not_interested"
toggle_list() (add)   → signal +0.6  reason "added_to_list"
hide_game()           → signal -0.4  reason "hidden"
open_store_page()     → signal +0.3  reason "opened_store"

# Ajuste proporcional en apply_feedback():
adjustment = signal * (1.0 - abs(current) * 0.3)
new_val = clamp(current + adjustment, -1.0, +1.0)
```

`load_feedback_profile()` / `save_feedback_signal()` — lectura y escritura, fire-and-forget.

#### Afinidad por tags

```python
def tag_overlap(game_labels, user_profile) -> float:
    overlap      = sum(profile[tag] for tag in game_tags if tag in profile)
    max_possible = sum(sorted(profile.values(), reverse=True)[:len(game_tags)])
    return overlap / max_possible
```

Weighted tag overlap normalizado: mide qué fracción del potencial máximo de esos tags específicos alcanza el juego. Evita el problema del coseno que penaliza perfiles grandes.

#### Rating del usuario

`user_rating_score(game, owned_games, ratings)` → `float | None`

Usa `_informative_labels()`. Para cada label: promedio de ratings de juegos que lo comparten, ponderado por `1/sqrt(n)` (menos soporte = más específico = mayor peso). Retorna `None` si no hay datos → pesos renormalizados excluyendo W2.

#### Calidad de compra

```python
def purchase_quality_score(game) -> tuple[float, str]:
    # Metacritic → metacritic/100, "metacritic"
    # Solo review_score → (score/100) * (0.45 + 0.25 * confidence), "review_score"
    #   confidence = min(max(log10(evidence+1) - 2.0, 0.0) / 3.0, 1.0)
    # Sin datos → 0.25, "default"
```

#### Popularidad

| Reviews | Score |
|---|---|
| < 500 | 0.00 (filtrado en store_fetcher) |
| 500–999 | 0.20 |
| 1k | base log ≈ 0 |
| 10k | 0.33 |
| 100k | 0.67 |
| 1M | 1.00 |

#### Texto explicativo

```python
def generate_reason_text(game, score_breakdown, user_profile, ratings, owned_games) -> str:
# 5 casos en orden:
# 1. suppressed_tag_penalty → explica qué tags penalizan
# 2. afinidad > 0.65 → cita tags top + horas + juego similar valorado
# 3. trend > 0.5 → "estás jugando mucho X últimamente"
# 4. metacritic >= 85 con afinidad media → menciona score + variedad
# 5. Fallback → compatibilidad general con perfil

def generate_retomar_reason(game) -> str:
# Frase corta según horas jugadas (< 0.5h, < 2h, resto)
```

`_find_similar_rated(game, owned_games, ratings)` → `{"name", "rating", "shared_tags"}` del juego propio mejor valorado (≥4★) con más tags informativos en común.

#### Función principal

```python
def recommend(
    owned_games:        list[dict],
    store_catalog:      list[dict],
    ratings:            dict,
    mode:               str   = "retomar",    # "retomar" | "comprar"
    profile:            str   = "balanced",
    custom_weights:     dict  = None,
    n:                  int   = 20,
    candidate_appids:   set   = None,         # restringe candidatos (solo mode=retomar)
    not_interested_ids: set   = None,
    half_life_months:   float = 12.0,
) -> dict:                                    # {"results": list[dict], "meta": dict}
```

---

#### Modo A — Jugar a continuación (retomar)

Candidatos: juegos con `playtime_hours <= 2`.
Perfil con `build_effective_profile()` sobre juegos con > 2h.

**Fórmula:**
```
score = aff×W1 + (rat o 0)×W2 + mc×W3 + trend×W4
```
- Si rating no tiene datos: `denom = 1 - w2`; pesos renormalizados sin W2
- Metacritic null → 0.5 (neutro)
- Normalización por máximo del lote

`score_breakdown` por resultado: `affinity`, `rating` (con `excluded`), `metacritic`, `trend`, `top_matching_tags`, `similar_rated_game`, `score_raw`, `score_normalized`.

`meta`: `{"total_library", "candidates", "returned"}`

---

#### Modo B — Para comprar

Candidatos: juegos de `store_catalog.json` que el usuario no posee.

**Pipeline:**

1. **Pre-scoring** filtrando por `PURCHASE_MIN_AFFINITY = 0.18`:
   ```
   base = aff×W1 + (rat o 0)×W2 + qual×W3 + trend×W4
   ```

2. **Selección greedy** ordenados por `base`, calculando score final:
   ```
   base_score = base × variety + popularity_bonus + discount_bonus − dislike_penalty − ignored_penalty
   score_raw  = base_score × SUPPRESSED_TAG_PENALTY   (si tiene tag suprimido)
              = base_score                              (si no)
   ```
   - `variety = 0.85` si algún label apareció en los últimos 12 labels acumulados (≈ 3 juegos)
   - `popularity_bonus = pop × 0.05`
   - `discount_bonus = min(discount_pct/100 × 0.05, 0.05)`
   - `dislike_penalty = disliked_label_penalty() × 0.30`
   - `ignored_penalty = ignored_label_penalty() × 0.35`

3. **Normalización de batch**: máximo del lote = 100%, resto escala relativamente.

`score_breakdown` por resultado: `affinity`, `rating`, `metacritic` (con `source`), `trend`, `variety`, `discount`, `dislike`, `ignored`, `suppressed_tag_penalty` (bool), `top_matching_tags`, `similar_rated_game`, `score_raw`, `score_normalized`.

`meta`: `{"total_catalog", "candidates_scored", "returned"}`

---

#### Funciones de estadísticas del perfil

```python
def get_profile_stats(half_life_months=None):
    # Retorna top10 del perfil histórico (horas puras) y del perfil con decay
    # + achievements_summary:
    #   {games_with_data, avg_ratio, boosted_tags[{tag, boost_pct, extra_weight, games}]}

def get_profile_breakdown(half_life_months=None):
    # Por cada tag: {effective, base, rating_adj, feedback_adj}
    # + suppressed_tags: list[str]
```

---

### `main.py` ✅

- Ventana pywebview 1280×800, recuerda posición/tamaño en `data/window_state.json`
- Sin consola en Windows (ejecutar con `pythonw main.py`)
- Genera `assets/icon.png` automáticamente con PIL si no existe
- Menú nativo: "Actualizar datos" y "Acerca de"
- `STORE_CATALOG_TAG_PARSER_VERSION = 2` — versión esperada del catálogo

#### Lógica de refresh del catálogo

`_store_catalog_needs_refresh(catalog)` devuelve `True` si:
- El catálogo está vacío
- Alguno de los primeros 25 items tiene `tag_source != "store_page"` o `tag_parser_version != 2`
- Menos del 15% de los items tiene tags

`_build_store_fetch_inputs(games, ratings)` calcula:
- `top_genres`: top 6 por horas jugadas
- `owned_ids`: set de appids del usuario
- `seed_appids`: top 8 por `seed_score = horas + horas_2sem*8 + metacritic/10 + rating*25` (≥5h, sin ratings negativos)

#### API Python expuesta a JS (`window.pywebview.api.*`)

| Método | Retorno | Descripción |
|---|---|---|
| `load_games()` | `list[dict]` | Lista de juegos desde `steam_games.json` |
| `load_ratings()` | `dict` | Dict de ratings desde `ratings.json` |
| `save_rating(appid, rating, comment)` | `{"ok": True}` | Guarda rating + dispara feedback implícito |
| `run_recommender(category, n, profile, custom_weights)` | `{"results": [...], "meta": {...}}` | Recomendaciones "Para comprar". Auto-descarga/refresca `store_catalog.json`. |
| `run_recommender_library(list_id, n, profile, custom_weights)` | `{"results": [...], "meta": {...}}` | Recomendaciones "Jugar a continuación". Opcionalmente filtra por lista. |
| `load_recomm_profile()` | `dict\|None` | Perfil de recomendación guardado |
| `save_recomm_profile(profile, weights, half_life_months)` | `True` | Guarda perfil + sliders + decay en `recomm_profile.json` |
| `load_app_config()` | `dict` | `{steam_id, steam_api_key, configured, data_dir}` — `config.json` con fallback a `.env` |
| `save_app_config(steam_id, steam_api_key)` | `{"ok": True}` | Guarda credenciales en `config.json` |
| `get_genres()` | `list[str]` | Géneros únicos de la biblioteca (solo Steam genres) |
| `get_recommendation_labels()` | `list[str]` | Géneros Steam + top 80 tags por horas (sin ruido). Para filtro de "Para comprar". |
| `get_profile_stats(half_life_months)` | `dict` | Perfil histórico vs decay, top 10 tags, achievements summary |
| `get_profile_breakdown(half_life_months)` | `dict` | Desglose por tag: effective/base/rating_adj/feedback_adj + suppressed_tags |
| `get_feedback_summary()` | `dict` | Top 5 tags positivos/negativos del feedback implícito |
| `reset_feedback()` | `{"ok": True}` | Elimina `feedback_profile.json` |
| `get_lists()` | `dict` | Listas personalizadas del usuario |
| `toggle_list(appid, list_id)` | `{"ok", "lists"}` | Agrega/quita juego de lista + feedback implícito si agrega |
| `create_list(name)` | `{"id", "name"}` | Crea nueva lista |
| `rename_list(list_id, name)` | `{"ok"}` | Renombra lista |
| `delete_list(list_id)` | `{"ok"}` | Elimina lista |
| `load_not_interested_ids()` | `list[int]` | Appids descartados |
| `mark_not_interested(appid)` | `{"ok"}` | Marca "no me interesa" + feedback implícito |
| `unmark_not_interested(appid)` | `{"ok"}` | Quita de descartados |
| `load_hidden()` | `list[int]` | Appids ocultos en biblioteca |
| `hide_game(appid)` | `{"ok"}` | Oculta juego + feedback implícito |
| `unhide_game(appid)` | `{"ok"}` | Muestra juego oculto |
| `get_owned_dlcs(appid)` | `list[dict]` | DLCs del juego (consulta Steam API en paralelo) |
| `open_store_page(appid)` | `{"ok"}` | Abre Steam Store en el navegador + feedback implícito |
| `start_fetch()` | `{"ok"}` | Lanza scraping de Steam en hilo secundario |

---

### `ui/index.html` ✅

Un solo archivo con todo inline (CSS + JS). Cuatro secciones:

- **Biblioteca** — grid con búsqueda, filtro de géneros, ordenamiento, ocultar Early Access/gratis. Panel lateral con detalle del juego + rating (5★ + comentario) + gestión de listas + DLCs + botón Steam Store.
- **Recomendaciones** — tabs "Jugar a continuación" (retomar) y "Para comprar". Selector de perfil (balanced/relax/explore/value/personalizado) + sliders de pesos + slider de decaimiento temporal (`half_life_months`). Botón descarta juegos ("no me interesa"). Filtros: categoría (usa `get_recommendation_labels()`), ocultar Early Access/gratis, Metacritic mínimo. Status muestra `N resultados · catálogo: X · puntuados: Y` en modo comprar. Modal de detalle incluye `reason_text`, `top_matching_tags`, `similar_rated_game`, `score_breakdown` con mini barras por componente, indicador de tag suprimido.
- **Estadísticas** — tarjetas resumen (total juegos, horas, valorados), gráfico de barras de géneros por CSS, tabla top 15 juegos por horas. Sección "Perfil de gustos" con comparativa histórico vs decay. Sección "Perfil de feedback" con top tags positivos/negativos y botón reset.
- **Listas** — listas personalizadas del usuario, asignación multi-lista.

Las tarjetas de recomendación muestran `tags` si están disponibles, si no `genres`. Hasta 3 etiquetas por tarjeta. Siguen `prefers-color-scheme`.

El JS maneja el formato `{results, meta}` que devuelve el backend:
```js
if (results && !Array.isArray(results) && Array.isArray(results.results)) {
    meta    = results.meta || null;
    results = results.results;
}
```

---

## Datos del usuario

- **Steam ID**: `76561198315629428`
- **API Key**: variable de entorno `STEAM_API_KEY` o `config.json` (nunca hardcodear en el código)

> ⚠️ La API Key original fue expuesta. Siempre leer desde variable de entorno o `config.json`:
> ```python
> import os
> API_KEY = os.getenv("STEAM_API_KEY")
> ```

---

## Rate limits — post junio 2025

Steam endureció sus límites desde el 1 de junio de 2025. El header `Retry-After` ahora siempre viene en los 429 (60–120 segundos). **Nunca ignorarlo** — ignorarlo puede escalar a ban temporal (503).

| API | Límite real | Constante en código | Notas |
|---|---|---|---|
| Steam Web API (con key) | ~25 req/s | `SLEEP_WEB_API = 0.05` | GetOwnedGames, GetPlayerSummaries, etc. |
| Steam Store API (`appdetails`) | ~200 req/5min | `SLEEP_STORE_API = 1.6` | Comparte pool con store pages HTML |
| Steam Store Page (HTML) | ~200 req/5min | `SLEEP_STORE_PAGE = 1.6` | Mismo pool que appdetails |
| Review API (`/appreviews/`) | ~100 req/5min | `SLEEP_REVIEW_API = 3.0` | Pool separado, más restrictivo |
| SteamSpy API | ~4 req/s | `SLEEP_STEAMSPY = 0.3` | Solo fallback de biblioteca |

Todas las constantes definidas en `steam_fetcher.py`. Nunca hardcodear `time.sleep()` con números — usar las constantes.

### `safe_get()` — helper global obligatorio

**Todos los `requests.get()` del proyecto deben pasar por `safe_get()`**, definida en `steam_fetcher.py` e importada por `store_fetcher.py`.

```python
def safe_get(url, params=None, headers=None, max_retries=5):
    for attempt in range(max_retries):
        r = requests.get(url, params=params, headers=headers, timeout=15)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", 60))
            print(f"  429 — esperando {wait}s (intento {attempt+1}/{max_retries})")
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r
    return None   # agotó reintentos — nunca lanza excepción
```

### Headers globales

```python
STEAM_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Cookie": "birthtime=0; mature_content=1; "
              "wants_mature_content=1; lastagecheckage=1-0-1990"
}
```

Usar `STEAM_HEADERS` en todas las llamadas a store pages HTML y `/appreviews/`.
Para Web API (con key) usar solo el `User-Agent`, sin cookie.

---

## Setup del entorno

```bash
# Instalar dependencias
py -m pip install -r requirements.txt

# Variables de entorno — ya existe el archivo .env en la raíz con los valores reales
# STEAM_API_KEY=...
# STEAM_ID=76561198315629428

# Obtener biblioteca de Steam (tarda varios minutos por rate limit)
py steam_fetcher.py

# Lanzar la app
pythonw main.py        # sin consola (producción)
py main.py             # con consola (debug)

# Crear acceso directo en el escritorio
py setup.py
```

> `store_fetcher.py` **no necesita ejecutarse manualmente** — se invoca automáticamente desde la app al buscar recomendaciones de compra. El catálogo se refresca si tiene más de 24 horas O si los items no tienen `tag_source == "store_page"` y `tag_parser_version == 2`.
> Al actualizar `store_fetcher.py` (nuevos filtros), incrementar `STORE_CATALOG_VERSION` en `store_fetcher.py` y `STORE_CATALOG_TAG_PARSER_VERSION` en `main.py`.
> Al actualizar el parser de tags de la biblioteca, incrementar `LIBRARY_TAGS_VERSION` en `steam_fetcher.py`.

---

## Nuevos endpoints en steam_fetcher.py (pendientes de implementar)

### `get_curated_app_list(api_key)` 🔲
```
GET https://api.steampowered.com/IStoreService/GetAppList/v1/
Params: key, include_games=true, include_dlc=false,
        include_software=false, include_videos=false,
        include_hardware=false, max_results=50000
```
Retorna `set[int]` de appids. Guardar en `data/curated_applist.json` con timestamp.
Refrescar si tiene más de 7 días. Usar como whitelist en `store_fetcher.py`.

### `get_featured_categories()` 🔲
```
GET https://store.steampowered.com/api/featuredcategories/
```
Parsear `top_sellers`, `new_releases`, `coming_soon`, `specials`.
Extraer appids de cada sección. Guardar en `data/featured_categories.json`. TTL 6 horas.
Usar como fuente adicional de candidatos en `store_fetcher.py`.

### `get_review_summary(appid)` 🔲
```
GET https://store.steampowered.com/appreviews/<appid>
Params: json=1, language=all, purchase_type=all
```
Retorna `{"review_score", "review_score_desc", "total_positive", "total_negative", "total_reviews"}`.
Usar `SLEEP_REVIEW_API = 3.0` entre llamadas. Nunca lanza excepción.

---

## Mejoras del algoritmo pendientes

### Cascade formal como arquitectura de candidatos 🔲
Formalizar el pipeline de candidatos en tres fases explícitas en `store_fetcher.py`:
- **Fase 1** — Pool amplio: curated_applist + featured_categories + search por género + morelike
- **Fase 2** — Filtro de calidad: todos los filtros actuales + review_score_desc
- **Fase 3** — Scoring: `recommend()` existente sobre los candidatos filtrados

### NDCG como métrica de evaluación offline 🔲
Usar los 188+ ratings del usuario como ground truth para medir si el algoritmo mejora:
```python
def evaluate_ndcg(results, ratings, k=10):
    """
    relevancia: 5★→1.0, 4★→0.75, 3★→0.25, sin rating→0.0
    Mide si los juegos mejor valorados aparecen primero.
    """
```
Agregar a `py recommender.py` standalone para comparar antes/después de cambios.

### Sub-perfiles por contexto 🔲
En vez de un solo perfil, crear sub-perfiles automáticos por cluster de tags:
```python
SUB_PROFILES = {
    "inmersivo":   ["Story Rich", "RPG", "Atmospheric", "Open World"],
    "competitivo": ["Multiplayer", "FPS", "Strategy", "Co-op"],
    "casual":      ["Relaxing", "Indie", "Puzzle", "Simulation"],
    "desafio":     ["Souls-like", "Roguelike", "Difficult", "Platformer"]
}
```
Un "enrutador" ligero selecciona qué sub-perfil usar según el contexto de juego reciente.

---

## Notas para Claude Code

- Siempre que modifiques `steam_fetcher.py`, mantén la firma de `build_game_dataset()` para no romper `main.py`
- El JSON en `data/` nunca se commitea (agregar al `.gitignore`)
- La API de pywebview entre Python y JS es asíncrona — en JS usar `await window.pywebview.api.metodo()`
- Los gráficos van con SVG o Canvas puro, sin Chart.js ni D3
- Un solo archivo `ui/index.html` con todo inline (CSS + JS), sin archivos separados
- `recommender.py` debe poder ejecutarse standalone: `py recommender.py` imprime top 10 en consola
- El campo `score_breakdown` en cada recomendación es obligatorio — la UI lo usa para explicar por qué se recomendó
- Los perfiles están definidos como constante `PROFILES` en `recommender.py`, no hardcodeados en la UI
- `store_fetcher.py` reutiliza `get_app_details()` y `get_store_page_metadata()` de `steam_fetcher.py`, no duplicar
- Ambos modos usan `_labels(game)` (tags si existen, si no genres) — catálogo y biblioteca tienen tags de store page
- `recommend()` retorna `{"results": list, "meta": dict}` — nunca una lista directa
- `run_recommender()` y `run_recommender_library()` en `main.py` pasan el dict completo al JS
- Las tarjetas de recomendación muestran `tags` si están disponibles (más descriptivos), fallback a `genres`
- El filtro de categoría en "Para comprar" usa `get_recommendation_labels()` (no `get_genres()`) para tener acceso a tags de la biblioteca del usuario
- Los bonus/penalizaciones de comprar van **fuera** del vector ponderado W1–W4 — el `score_raw` puede estar fuera del rango normal antes de la normalización de batch
- `not_interested_ids` se pasa a `recommend()` desde `run_recommender()` en `main.py`
- `_informative_labels()` filtra `GENERIC_RATING_LABELS` — úsalo cuando la señal de rating importa. `_labels()` para afinidad y tendencia
- `purchase_quality_score()` aplica un factor de confianza logarítmico al `review_score` — no es una simple división por 100
- El perfil combina 3 capas: 50% decay+logros (base), 30% ratings explícitos, 20% feedback implícito
- `SUPPRESSED_TAG_PENALTY = 0.5` — candidatos con tags suprimidos bajan a la mitad de score, no se excluyen
- El feedback implícito se registra en `_record_feedback()` y se persiste en `feedback_profile.json`; se aplica via `build_effective_profile()` en cada sesión de recomendaciones
- Las credenciales se guardan en `config.json` via `save_app_config()` — la UI de onboarding las captura antes de cualquier fetch
- `app_paths.py` es el punto central de rutas — no hardcodear paths en otros módulos
- `app_paths.py` se llama al inicio de cada módulo (`migrate_legacy_data()`, `ensure_app_dirs()`) — no duplicar esa lógica
- **`safe_get()` es obligatorio** — ningún módulo puede llamar `requests.get()` directamente; todo pasa por `safe_get()` de `steam_fetcher.py`
- **Nunca hardcodear `time.sleep()`** — usar siempre las constantes `SLEEP_WEB_API`, `SLEEP_STORE_API`, `SLEEP_STORE_PAGE`, `SLEEP_REVIEW_API`, `SLEEP_STEAMSPY`
- **`STEAM_HEADERS`** con cookie `birthtime` debe usarse en todas las llamadas a store pages HTML y `/appreviews/`
- `curated_applist.json` debe cargarse como `set[int]` para O(1) lookup — nunca como lista
- `featured_categories.json` y `curated_applist.json` tienen TTL propio — verificar timestamp antes de usar
- Al implementar `get_review_summary()`, usar `SLEEP_REVIEW_API = 3.0` — tiene pool separado del store API
- `STORE_CATALOG_VERSION` en `store_fetcher.py` debe incrementarse cuando se agreguen nuevas fuentes o filtros de calidad
