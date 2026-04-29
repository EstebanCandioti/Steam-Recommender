"""
recommender.py
--------------
Algoritmo de recomendación en dos modos:

  recommend(..., mode="retomar")  — juegos de la biblioteca con ≤ 2h jugadas.
  recommend(..., mode="comprar")  — catálogo de tienda (store_catalog.json).

Perfiles de pesos (PROFILES):
  balanced · relax · explore · value

Uso standalone:
    py recommender.py       # imprime top 10 recomendaciones en consola
"""

import json
import math
import time
import html
import re
from datetime import datetime
from pathlib import Path

import numpy as np

from app_logger import get_logger
from app_paths import DATA_DIR as _DATA_DIR, ensure_app_dirs, migrate_legacy_data

migrate_legacy_data()
ensure_app_dirs()
LOGGER = get_logger("recommender")
_SECONDS_PER_MONTH = 2_629_800   # 30.44 días × 86400
ACHIEVEMENT_BOOST_K = 0.35
FEEDBACK_HALF_LIFE_DAYS = 180

# Pesos de las tres fuentes del perfil efectivo
PROFILE_WEIGHTS = {"base": 0.50, "ratings": 0.30, "feedback": 0.20}
# Umbral por debajo del cual un tag se considera "suprimido" en el perfil efectivo
SUPPRESSED_TAG_THRESHOLD = -0.4
# Factor de penalización para candidatos con un tag suprimido
SUPPRESSED_TAG_PENALTY = 0.5

FEEDBACK_WEIGHT = 0.35            # usado en el método antiguo (compatibilidad)
FEEDBACK_NEGATIVE_EXCLUDE = -0.5  # ya no excluye; ahora suprime con SUPPRESSED_TAG_THRESHOLD

# Mapeo de rating (1–5) a señal de ajuste de perfil
_RATING_TO_SIGNAL = {1: -1.0, 2: -0.5, 3: 0.0, 4: 0.6, 5: 1.0}

# ─── Perfiles de recomendación ────────────────────────────────────────────────

PROFILES: dict[str, dict[str, float]] = {
    "balanced": {"w1": 0.40, "w2": 0.30, "w3": 0.15, "w4": 0.15},
    "relax":    {"w1": 0.55, "w2": 0.25, "w3": 0.05, "w4": 0.15},
    "explore":  {"w1": 0.20, "w2": 0.05, "w3": 0.20, "w4": 0.55},
    "value":    {"w1": 0.25, "w2": 0.25, "w3": 0.40, "w4": 0.10},
}

PROFILE_FIT_WEIGHT: dict[str, float] = {
    "balanced": 0.00,
    "relax": 0.22,
    "explore": 0.22,
    "value": 0.20,
}

PROFILE_FIT_TAGS: dict[str, dict[str, set[str]]] = {
    "relax": {
        "positive": {
            "Relaxing", "Cozy", "Casual", "Puzzle", "Wholesome", "Cute",
            "Exploration", "Atmospheric", "Beautiful", "Colorful",
        },
        "negative": {
            "Horror", "Survival Horror", "Difficult", "Souls-like", "Gore",
            "Violent", "Competitive", "PvP",
        },
    },
    "explore": {
        "positive": {
            "Mystery", "Exploration", "Experimental", "Indie", "Surreal",
            "Adventure", "Immersive Sim", "Choices Matter", "Roguelike",
            "Story Rich",
        },
        "negative": set(),
    },
}

# ─── Sub-perfiles por contexto ───────────────────────────────────────────────

DEFAULT_SUB_PROFILE_COUNT = 5
MIN_SUB_PROFILE_COUNT = 4
SUB_PROFILE_MIN_SHARE = 0.30  # fracción mínima de horas recientes para considerarlo activo
SUB_PROFILE_BOOST = 0.12
SUB_PROFILE_MIN_BASE_GAMES = 6
SUB_PROFILE_MIN_CLUSTER_SIZE = 2
SUB_PROFILE_CORE_TAGS = 5
SUB_PROFILE_TAGS_OUTPUT = 8
SUB_PROFILES_FILE = _DATA_DIR / "sub_profiles.json"
SUB_PROFILE_BOOST_MANUAL = 0.35
SUB_PROFILE_MATCH_WEIGHT = 0.10
SUB_PROFILE_MATCH_WEIGHT_MANUAL = 0.18
RETOMAR_MAX_HOURS = 2.0
RETOMAR_MAX_HOURS_MANUAL_SUB = 10.0
SUB_PROFILE_CORE_MATCH_MIN = 1
SUB_PROFILE_CORE_MATCH_WEIGHT = 0.22
SUB_PROFILE_CORE_MATCH_WEIGHT_MANUAL = 0.32
SUB_PROFILE_NONCORE_MATCH_WEIGHT = 0.10
SUB_PROFILE_NONCORE_MATCH_WEIGHT_MANUAL = 0.16


def _load_hidden_ids() -> set[int]:
    path = _DATA_DIR / "hidden_games.json"
    if not path.exists():
        return set()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return {int(a) for a in data} if isinstance(data, list) else set()
    except Exception:
        return set()


def _select_base_games(owned_games: list[dict], ratings: dict) -> list[dict]:
    """Juegos base para clustering: rating >=4 o top horas jugadas."""
    hidden_ids = _load_hidden_ids()
    rated = [
        g for g in owned_games
        if g.get("appid") not in hidden_ids
        and str(g.get("appid")) in ratings
        and float(ratings[str(g["appid"])]["rating"]) >= 4
    ]
    if len(rated) >= SUB_PROFILE_MIN_BASE_GAMES:
        return rated
    candidates = [g for g in owned_games if g.get("appid") not in hidden_ids]
    top_hours = sorted(
        candidates,
        key=lambda g: float(g.get("playtime_hours", 0) or 0),
        reverse=True,
    )[: max(SUB_PROFILE_MIN_BASE_GAMES, len(rated))]
    seen = set()
    base = []
    for g in rated + top_hours:
        aid = g.get("appid")
        if aid in seen:
            continue
        seen.add(aid)
        base.append(g)
    return base


def _tags_vector(tags: list[str], vocab_index: dict[str, int]) -> np.ndarray:
    vec = np.zeros(len(vocab_index), dtype=float)
    for t in tags:
        idx = vocab_index.get(t)
        if idx is not None:
            vec[idx] = 1.0
    return vec


def build_dynamic_sub_profiles(owned_games: list[dict], ratings: dict) -> list[dict]:
    """
    Genera sub-perfiles dinámicos usando clustering sobre tags core del usuario.
    Retorna lista de dicts: {name, label, tags, size}.
    """
    base_games = _select_base_games(owned_games, ratings)
    if len(base_games) < SUB_PROFILE_MIN_BASE_GAMES:
        return []

    core_sets = []
    for g in base_games:
        core = _core_labels(g, limit=SUB_PROFILE_CORE_TAGS)
        if core:
            core_sets.append(core)
    if len(core_sets) < SUB_PROFILE_MIN_BASE_GAMES:
        return []

    vocab = sorted({t for tags in core_sets for t in tags})
    if not vocab:
        return []
    vocab_index = {t: i for i, t in enumerate(vocab)}
    X = np.vstack([_tags_vector(tags, vocab_index) for tags in core_sets])
    n_samples = X.shape[0]
    target_k = DEFAULT_SUB_PROFILE_COUNT if n_samples >= DEFAULT_SUB_PROFILE_COUNT else max(1, n_samples)
    if target_k >= MIN_SUB_PROFILE_COUNT:
        k = target_k
    else:
        k = target_k

    rng = np.random.default_rng(42)
    initial_idx = rng.choice(n_samples, size=k, replace=False)
    centers = X[initial_idx].copy()

    for _ in range(12):
        sims = X @ centers.T
        labels = np.argmax(sims, axis=1)
        new_centers = []
        for i in range(k):
            cluster = X[labels == i]
            if len(cluster) == 0:
                new_centers.append(centers[i])
                continue
            new_centers.append(cluster.mean(axis=0))
        new_centers = np.vstack(new_centers)
        if np.allclose(new_centers, centers):
            break
        centers = new_centers

    clusters: list[list[int]] = [[] for _ in range(k)]
    for idx, lbl in enumerate(labels):
        clusters[int(lbl)].append(idx)

    profiles = []
    for i, idxs in enumerate(clusters):
        if len(idxs) < SUB_PROFILE_MIN_CLUSTER_SIZE:
            continue
        tag_scores: dict[str, float] = {}
        for idx in idxs:
            game = base_games[idx]
            core_tags = _core_labels(game, limit=SUB_PROFILE_CORE_TAGS)
            rating_val = 1.0
            r = ratings.get(str(game.get("appid")))
            if r and float(r.get("rating", 0)) >= 4:
                rating_val = 1.2
            hours = float(game.get("playtime_hours", 0) or 0)
            weight = 1.0 + min(hours / 50.0, 1.0)
            for tag in core_tags:
                tag_scores[tag] = tag_scores.get(tag, 0.0) + weight * rating_val
        if not tag_scores:
            continue
        ordered = sorted(tag_scores.items(), key=lambda x: (-x[1], x[0]))
        top_tags = [t for t, _ in ordered[:SUB_PROFILE_TAGS_OUTPUT]]
        label = " / ".join(top_tags[:2]) if top_tags else f"Perfil {i+1}"
        profiles.append({
            "name": f"perfil_{i+1}",
            "label": label,
            "tags": top_tags,
            "size": len(idxs),
        })

    return profiles


def load_sub_profiles() -> list[dict]:
    if not SUB_PROFILES_FILE.exists():
        return []
    try:
        with open(SUB_PROFILES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            profiles = data.get("profiles", [])
        else:
            profiles = data
        return profiles if isinstance(profiles, list) else []
    except Exception:
        return []


def save_sub_profiles(profiles: list[dict]) -> None:
    try:
        payload = {
            "updated_at": int(time.time()),
            "profiles": profiles,
        }
        with open(SUB_PROFILES_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        LOGGER.warning("No se pudo guardar sub_profiles.json", exc_info=True)


def get_sub_profiles(owned_games: list[dict], ratings: dict, force_rebuild: bool = False) -> list[dict]:
    profiles = load_sub_profiles() if not force_rebuild else []
    if not profiles or len(profiles) < MIN_SUB_PROFILE_COUNT:
        profiles = build_dynamic_sub_profiles(owned_games, ratings)
        if profiles:
            save_sub_profiles(profiles)
    return profiles


def detect_active_sub_profile(games: list[dict], sub_profiles: list[dict]) -> dict | None:
    """
    Detecta el sub-perfil más activo basándose en la actividad reciente.
    """
    if not sub_profiles:
        return None
    hidden_ids = _load_hidden_ids()
    tag_hours: dict[str, float] = {}
    for g in games:
        if g.get("appid") in hidden_ids:
            continue
        hrs = float(g.get("playtime_2weeks_hours", 0) or 0)
        if hrs <= 0:
            continue
        for tag in (g.get("tags") or g.get("genres", [])):
            tag_hours[tag] = tag_hours.get(tag, 0.0) + hrs

    if not tag_hours:
        return None

    scores: dict[str, float] = {}
    for info in sub_profiles:
        score = sum(tag_hours.get(tag, 0.0) for tag in info.get("tags", []))
        if score > 0:
            scores[info["name"]] = score

    if not scores:
        return None

    total = sum(scores.values())
    winner = max(scores, key=lambda k: scores[k])
    if scores[winner] / total < SUB_PROFILE_MIN_SHARE:
        return None

    info = next((p for p in sub_profiles if p["name"] == winner), None)
    if not info:
        return None

    winning_tags = sorted(
        [t for t in info.get("tags", []) if tag_hours.get(t, 0) > 0],
        key=lambda t: tag_hours[t], reverse=True,
    )[:3]

    return {"name": winner, "label": info.get("label"), "tags": winning_tags}


def apply_sub_profile_bias(profile: dict[str, float], sub_tags: list[str], boost: float) -> dict[str, float]:
    """
    Refuerza suavemente las tags del sub-perfil activo sin alterar la forma general del perfil.
    Solo empuja valores positivos para no amplificar penalizaciones negativas.
    """
    if not profile or not sub_tags or boost <= 0:
        return profile
    adjusted = dict(profile)
    for tag in sub_tags:
        val = adjusted.get(tag, 0.0)
        if val > 0:
            adjusted[tag] = val * (1 + boost)
    max_val = max(adjusted.values(), default=1.0)
    if max_val <= 0:
        return adjusted
    return {tag: val / max_val for tag, val in adjusted.items()}


PURCHASE_POPULARITY_BONUS_WEIGHT = 0.05
PURCHASE_DISCOUNT_BONUS_MAX = 0.05
PURCHASE_VARIETY_PENALTY = 0.85
PURCHASE_MIN_AFFINITY = 0.18
DISLIKED_LABEL_MAX_SCORE = 0.58
DISLIKED_LABEL_MIN_SUPPORT = 2
DISLIKED_LABEL_PENALTY_WEIGHT = 0.30
IGNORED_LABEL_PENALTY_WEIGHT = 0.35
GENERIC_RATING_LABELS: set[str] = {
    "Singleplayer", "Multiplayer", "Indie", "Action", "Adventure", "RPG",
    "Strategy", "Simulation", "Casual", "Free to Play", "2D", "3D",
    "Open World", "Story Rich", "Atmospheric", "Co-op", "Online Co-Op",
    "Early Access", "Great Soundtrack", "Third Person", "First-Person",
    "Controller", "Mouse only", "Keyboard Only", "Touch-Friendly",
    "Split Screen", "Local Multiplayer", "Local Co-Op",
    "Remote Play Together", "Remote Play on Phone", "Remote Play on Tablet",
    "Remote Play on TV", "Family Friendly", "Linear",
}

# Tags explícitamente recortados para matching/similitud (no deben impulsar recomendaciones)
BLOCKED_MATCH_TAGS: set[str] = {
    "Controller",
    "Replay Value",
    "Family Friendly",
    "Linear",
    "VR",
}

NON_GAME_CATEGORY_MARKERS: set[str] = {"downloadable content", "contenido descargable"}
NON_GAME_NAME_PATTERNS: tuple[str, ...] = (
    "soundtrack",
    "artbook",
    "fan pack",
    "supporter pack",
    "season pass",
    "starter pack",
    "deluxe pack",
    "ost",
)
LOW_CONFIDENCE_RECOMMENDATIONS = 2500


# ─── Helper: etiquetas efectivas ─────────────────────────────────────────────

def _labels(game: dict) -> list[str]:
    """Usa tags del juego si están disponibles, si no cae a genres."""
    tags = game.get("tags") or []
    return tags if tags else game.get("genres", [])


def _sanitize_tag_text(tag: str) -> str:
    cleaned = html.unescape(str(tag or ""))
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    lowered = cleaned.lower()
    if (
        not cleaned
        or cleaned == "+"
        or len(cleaned) > 60
        or lowered in {"tags", "read more", "see all"}
        or "popular user-defined tags" in lowered
        or "add your own tags" in lowered
        or "sign in" in lowered
        or "review" in lowered
    ):
        return ""
    return cleaned


def _sanitize_tag_list(tags: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        tag = _sanitize_tag_text(raw)
        if not tag or tag in seen:
            continue
        seen.add(tag)
        cleaned.append(tag)
    return cleaned


def _compute_feedback_decay(timestamp: str | None) -> float:
    """Decay exponencial por antigüedad (half-life en días)."""
    if not timestamp:
        return 1.0
    try:
        dt = datetime.strptime(timestamp, "%Y-%m-%d")
    except Exception:
        return 1.0
    age_days = max((datetime.now() - dt).days, 0)
    if FEEDBACK_HALF_LIFE_DAYS <= 0:
        return 1.0
    return math.exp(-math.log(2) * age_days / FEEDBACK_HALF_LIFE_DAYS)


def _informative_labels(game: dict) -> list[str]:
    """Etiquetas menos genéricas para capturar gustos concretos."""
    labels = _labels(game)
    filtered = [
        label for label in labels
        if label not in GENERIC_RATING_LABELS and label not in BLOCKED_MATCH_TAGS
    ]
    return filtered if filtered else labels


def _core_labels(game: dict, limit: int = 5) -> list[str]:
    """
    Tags "core" del juego: las primeras en el orden original.
    Steam suele ordenar esas primeras como las más representativas.
    """
    labels = _labels(game)
    seen: set[str] = set()
    core: list[str] = []
    for label in labels:
        if label in BLOCKED_MATCH_TAGS:
            continue
        if label in seen:
            continue
        seen.add(label)
        core.append(label)
        if len(core) >= limit:
            break
    return core


def _top_matching_tags(game: dict, profile: dict[str, float], limit: int = 4) -> list[str]:
    """
    Prioriza tags core para explicaciones y matching; luego completa con tags informativas.
    """
    core = [t for t in _core_labels(game, limit=limit) if profile.get(t, 0) > 0.3]
    if len(core) >= limit:
        return core[:limit]
    extra = [
        t for t in _informative_labels(game)
        if t not in core and profile.get(t, 0) > 0.3
    ]
    return (core + extra)[:limit]


def sub_profile_match_score(game: dict, sub_tags: list[str]) -> float:
    """
    Score 0..1 basado en cuántas tags del sub-perfil están presentes.
    Las tags core del juego pesan más.
    """
    if not sub_tags:
        return 0.0
    labels = _labels(game)
    if not labels:
        return 0.0
    label_set = set(labels)
    core_set = set(_core_labels(game))
    total = len(sub_tags)
    if total <= 0:
        return 0.0
    score = 0.0
    for tag in sub_tags:
        if tag not in label_set:
            continue
        score += 1.0 if tag in core_set else 0.5
    return min(1.0, score / total)


def sub_profile_core_stats(game: dict, sub_tags: list[str]) -> tuple[int, int]:
    """Devuelve (core_matches, noncore_matches) con respecto a tags del sub-perfil."""
    if not sub_tags:
        return 0, 0
    labels = _labels(game)
    if not labels:
        return 0, 0
    label_set = set(labels)
    core_set = set(_core_labels(game))
    core_matches = 0
    noncore_matches = 0
    for tag in sub_tags:
        if tag not in label_set:
            continue
        if tag in core_set:
            core_matches += 1
        else:
            noncore_matches += 1
    return core_matches, noncore_matches


def disliked_label_penalty(
    game: dict,
    owned_games: list[dict],
    ratings: dict,
) -> float:
    """
    Penaliza etiquetas que el usuario ha valorado consistentemente mal.
    Retorna 0..1, donde 1 implica fuerte señal de rechazo.
    """
    target_labels = _informative_labels(game)
    if not target_labels:
        return 0.0

    rated_games = [
        (g, float(ratings[str(g["appid"])]["rating"]) / 5.0)
        for g in owned_games
        if str(g["appid"]) in ratings
    ]
    penalties: list[tuple[float, float]] = []
    for label in target_labels:
        values = [
            rating_value
            for rated_game, rating_value in rated_games
            if label in _informative_labels(rated_game)
        ]
        if len(values) < DISLIKED_LABEL_MIN_SUPPORT:
            continue
        avg = sum(values) / len(values)
        if avg > DISLIKED_LABEL_MAX_SCORE:
            continue

        severity = (DISLIKED_LABEL_MAX_SCORE - avg) / DISLIKED_LABEL_MAX_SCORE
        confidence = min(len(values) / 4.0, 1.0)
        penalties.append((severity, confidence))

    if not penalties:
        return 0.0
    total_weight = sum(weight for _, weight in penalties) or 1.0
    return sum(severity * weight for severity, weight in penalties) / total_weight


def ignored_label_penalty(game: dict, ignored_games: list[dict]) -> float:
    """
    Penaliza candidatos muy parecidos a juegos que el usuario descartó manualmente.
    Retorna 0..1.
    """
    target_labels = set(_informative_labels(game))
    if not target_labels or not ignored_games:
        return 0.0

    penalties: list[float] = []
    for ignored in ignored_games:
        ignored_labels = set(_informative_labels(ignored))
        if not ignored_labels:
            continue
        shared = target_labels & ignored_labels
        if not shared:
            continue

        overlap = len(shared) / max(min(len(target_labels), len(ignored_labels)), 1)
        penalties.append(overlap)

    return max(penalties, default=0.0)


# ─── Perfil del usuario ───────────────────────────────────────────────────────

def build_user_profile(games: list[dict], use_tags: bool = True) -> dict[str, float]:
    """
    Vector ponderado por horas jugadas, normalizado 0–1.
    use_tags=True  → usa tags del juego si están disponibles (modo retomar).
    use_tags=False → usa genres de Steam API (modo comprar, para alinear con el catálogo).
    """
    profile: dict[str, float] = {}
    for game in games:
        hours = game.get("playtime_hours", 0)
        keys = _labels(game) if use_tags else game.get("genres", [])
        for label in keys:
            profile[label] = profile.get(label, 0) + hours
    max_val = max(profile.values(), default=1)
    return {g: v / max_val for g, v in profile.items()}


# ─── Decay temporal ──────────────────────────────────────────────────────────

def compute_decay_weight(game: dict, half_life_months: float = 12.0) -> float:
    """
    Peso temporal del juego en el perfil del usuario.

    Prioridad:
      1. playtime_2weeks_hours > 0  → boost proporcional a la fracción reciente
      2. last_played disponible     → decay exponencial exacto
      3. Sin datos                  → estimación por volumen de horas
    """
    lam = math.log(2) / (half_life_months * _SECONDS_PER_MONTH)
    now = time.time()

    # 1. Jugado en las últimas 2 semanas → boost
    recent = float(game.get("playtime_2weeks_hours", 0) or 0)
    if recent > 0:
        total = max(float(game.get("playtime_hours", 1) or 1), 1.0)
        return min(1.0 + recent / total, 2.5)

    # 2. Timestamp exacto de última sesión
    last_played = game.get("last_played")
    if last_played:
        seconds_ago = now - float(last_played)
        return math.exp(-lam * max(seconds_ago, 0))

    # 3. Estimación por horas totales (sin actividad reciente conocida)
    hours = float(game.get("playtime_hours", 0) or 0)
    if hours > 100:
        assumed = 18
    elif hours > 20:
        assumed = 24
    else:
        assumed = 30
    return math.exp(-lam * assumed * _SECONDS_PER_MONTH)


def build_user_profile_with_decay(
    games: list[dict],
    half_life_months: float = 12.0,
    use_achievement_boost: bool = True,
) -> dict[str, float]:
    """
    Perfil de tags ponderado por horas × decay temporal, normalizado 0–1.
    Tags con peso efectivo < 1% del máximo se descartan como ruido.
    """
    profile: dict[str, float] = {}
    for game in games:
        hours = float(game.get("playtime_hours", 0) or 0)
        if hours == 0:
            continue
        weight = compute_decay_weight(game, half_life_months)
        achievement_ratio = float(game.get("achievement_ratio", 0.0) or 0.0) if use_achievement_boost else 0.0
        effective = hours * weight * (1 + achievement_ratio * ACHIEVEMENT_BOOST_K)
        for tag in (game.get("tags") or game.get("genres", [])):
            profile[tag] = profile.get(tag, 0.0) + effective

    max_val = max(profile.values(), default=1.0)
    threshold = max_val * 0.01
    return {tag: val / max_val for tag, val in profile.items() if val >= threshold}


# ─── Afinidad por tags (reemplaza similitud coseno) ───────────────────────────

def tag_overlap(game_labels: list[str], user_profile: dict[str, float]) -> float:
    """
    Weighted tag overlap normalizado por el máximo posible.

    Mide qué fracción del potencial de esos tags específicos alcanza el juego,
    en vez de penalizar que el perfil tenga muchos géneros (problema del coseno).

      overlap      = sum(profile[tag] for tag in game_tags if tag in profile)
      max_possible = sum de los N mejores valores del perfil (N = len(game_tags))
      result       = overlap / max_possible
    """
    if not game_labels or not user_profile:
        return 0.0
    overlap      = sum(user_profile.get(tag, 0) for tag in game_labels)
    max_possible = sum(sorted(user_profile.values(), reverse=True)[:len(game_labels)])
    return overlap / max_possible if max_possible > 0 else 0.0


# ─── Rating del usuario ───────────────────────────────────────────────────────

def _profile_tag_hits(labels: list[str], wanted: set[str]) -> float:
    if not labels or not wanted:
        return 0.0
    score = 0.0
    for idx, label in enumerate(labels[:12]):
        if label not in wanted:
            continue
        score += 1.0 if idx < 5 else 0.45
    return min(score / 3.0, 1.0)


def profile_fit_score(
    game: dict,
    profile: str,
    user_profile: dict[str, float],
    metacritic_score: float,
    rating_score: float | None,
    trend: float,
) -> float:
    """
    Intencion del perfil activo, separada de los pesos base.

    Los pesos w1..w4 cambian el balance general; esta capa hace que cada perfil
    tenga una personalidad visible en el ranking y explicable en la UI.
    """
    if profile == "balanced":
        return 0.0

    labels = _labels(game)
    informative = _informative_labels(game)

    if profile == "relax":
        cfg = PROFILE_FIT_TAGS["relax"]
        positive = _profile_tag_hits(labels, cfg["positive"])
        negative = _profile_tag_hits(labels, cfg["negative"])
        return max(0.0, min(1.0, 0.45 + positive * 0.45 - negative * 0.35))

    if profile == "explore":
        matched = [tag for tag in informative if user_profile.get(tag, 0) > 0]
        if matched:
            niche = sum(1 for tag in matched if user_profile.get(tag, 0) < 0.45) / len(matched)
        else:
            niche = 0.0
        exploratory_tags = _profile_tag_hits(labels, PROFILE_FIT_TAGS["explore"]["positive"])
        return max(0.0, min(1.0, 0.25 + trend * 0.35 + niche * 0.25 + exploratory_tags * 0.15))

    if profile == "value":
        quality = metacritic_score
        if rating_score is not None:
            quality = quality * 0.65 + rating_score * 0.35
        achievement_total = int(game.get("achievements_total", 0) or 0)
        achievement_ratio = float(game.get("achievement_ratio", 0.0) or 0.0)
        completion_signal = 0.10 if achievement_total > 0 and achievement_ratio < 0.35 else 0.0
        return max(0.0, min(1.0, quality + completion_signal))

    return 0.0


def user_rating_score(
    game: dict,
    owned_games: list[dict],
    ratings: dict,
) -> float | None:
    """
    Score de ratings más discriminante:
    favorece etiquetas específicas y no solo overlaps genéricos.

    Retorna None si no hay datos → el llamador excluye el componente y renormaliza pesos.
    """
    game_labels = _informative_labels(game)
    rated_games = [
        (g, float(ratings[str(g["appid"])]["rating"]) / 5.0)
        for g in owned_games
        if str(g["appid"]) in ratings
    ]
    if not rated_games:
        return None

    label_scores: list[tuple[float, float]] = []
    for label in game_labels:
        values: list[float] = []
        for rated_game, rating_value in rated_games:
            if label in _informative_labels(rated_game):
                values.append(rating_value)
        if not values:
            continue

        avg = sum(values) / len(values)
        # Etiquetas con menos soporte suelen ser más específicas e informativas.
        weight = 1.0 / math.sqrt(len(values))
        label_scores.append((avg, weight))

    if label_scores:
        total_weight = sum(weight for _, weight in label_scores) or 1.0
        return sum(avg * weight for avg, weight in label_scores) / total_weight

    # Fallback: overlap clásico, ponderado por cantidad de etiquetas específicas compartidas.
    target_labels = set(game_labels)
    overlaps: list[tuple[float, int]] = []
    for g in owned_games:
        shared = set(_informative_labels(g)) & target_labels
        if not shared:
            continue
        r = ratings.get(str(g["appid"]))
        if r:
            overlaps.append((float(r["rating"]) / 5.0, len(shared)))
    if not overlaps:
        return None
    total_weight = sum(weight for _, weight in overlaps) or 1.0
    return sum(score * weight for score, weight in overlaps) / total_weight


# ─── Tendencia reciente ───────────────────────────────────────────────────────

def build_trend_vector(games: list[dict]) -> dict[str, float]:
    """Vector de tags ponderado por horas jugadas en las últimas 2 semanas."""
    vector: dict[str, float] = {}
    for game in games:
        hrs = game.get("playtime_2weeks_hours", 0)
        if hrs == 0:
            continue
        for label in _labels(game):
            vector[label] = vector.get(label, 0) + hrs
    max_val = max(vector.values(), default=1)
    return {g: v / max_val for g, v in vector.items()}


def trend_score(game: dict, trend_vector: dict[str, float]) -> float:
    """Alineación del juego con lo que el usuario jugó esta semana."""
    if not trend_vector:
        return 0.0
    labels = _labels(game)
    scores = [trend_vector.get(g, 0) for g in labels]
    return sum(scores) / len(scores) if scores else 0.0


# ─── Popularidad ─────────────────────────────────────────────────────────────

def popularity_score(game: dict) -> float:
    """
    Escala logarítmica con base real en 1k reseñas.
    <500 → 0.0 (filtrado en store_fetcher, pero por si acaso)
    500–999 → 0.20 (muy poco conocido)
    1k → 0.0 … 10k → 0.33 … 100k → 0.67 … 1M → 1.0
    """
    reviews = game.get("recommendations", 0)
    if reviews < 500:
        return 0.0
    if reviews < 1000:
        return 0.20
    return min((math.log10(reviews) - 3) / 3.0, 1.0)


def purchase_quality_score(game: dict) -> tuple[float, str]:
    """
    Calidad percibida para recomendaciones de tienda.

    Metacritic sigue siendo la señal más fuerte.
    Cuando solo hay review_score de SteamSpy, se usa con un factor de confianza
    para no sobre-premiar juegos con metadata débil o demasiada volatilidad.
    """
    mc_raw = game.get("metacritic")
    if mc_raw is not None:
        return mc_raw / 100.0, "metacritic"

    review_score = float(game.get("review_score", 0) or 0)
    if review_score > 0:
        evidence = max(
            int(game.get("review_total", 0) or 0),
            int(game.get("recommendations", 0) or 0),
        )
        confidence = min(max(math.log10(evidence + 1) - 2.0, 0.0) / 3.0, 1.0)
        fallback_factor = 0.45 + 0.25 * confidence
        return (review_score / 100.0) * fallback_factor, "review_score"

    return 0.25, "default"


def should_skip_purchase_candidate(game: dict) -> bool:
    """Descarta entradas de catálogo poco confiables o que no son juegos reales."""
    content_type = str(game.get("content_type", "")).lower()
    if content_type and content_type != "game":
        return True

    platforms = game.get("platforms")
    if isinstance(platforms, dict):
        has_any = any(key in platforms for key in ("windows", "mac", "linux", "win"))
        if has_any:
            import sys
            if sys.platform.startswith("win"):
                if not bool(platforms.get("windows", platforms.get("win", False))):
                    return True
            elif sys.platform == "darwin":
                if not bool(platforms.get("mac", False)):
                    return True
            elif sys.platform.startswith("linux"):
                if not bool(platforms.get("linux", False)):
                    return True

    categories = {str(c).lower() for c in game.get("categories", [])}
    if categories & NON_GAME_CATEGORY_MARKERS:
        return True

    name_lower = str(game.get("name", "")).lower()
    if any(pattern in name_lower for pattern in NON_GAME_NAME_PATTERNS):
        return True

    has_quality_signal = (
        game.get("metacritic") is not None
        or float(game.get("review_score", 0) or 0) > 0
    )
    if not game.get("tags") and not has_quality_signal and game.get("recommendations", 0) < LOW_CONFIDENCE_RECOMMENDATIONS:
        return True

    return False


# ─── Feedback implícito ───────────────────────────────────────────────────────

def load_feedback_profile() -> dict:
    """Lee data/feedback_profile.json. Si no existe retorna estructura vacía."""
    path = _DATA_DIR / "feedback_profile.json"
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {"tag_adjustments": {}, "game_signals": {}, "version": 1}

            # Sanitizar ajustes de tags
            raw_adj = data.get("tag_adjustments", {}) if isinstance(data.get("tag_adjustments"), dict) else {}
            clean_adj: dict[str, float] = {}
            for raw_tag, score in raw_adj.items():
                tag = _sanitize_tag_text(raw_tag)
                if not tag:
                    continue
                try:
                    val = float(score)
                except Exception:
                    continue
                clean_adj[tag] = clean_adj.get(tag, 0.0) + val

            # Sanitizar señales y reconstruir ajustes con decay si hay tags por señal
            raw_signals = data.get("game_signals", {}) if isinstance(data.get("game_signals"), dict) else {}
            has_tagged_signals = False
            rebuild_adj: dict[str, float] = {}
            for appid, entry in raw_signals.items():
                if not isinstance(entry, dict):
                    continue
                tags = _sanitize_tag_list(entry.get("tags") or [])
                if not tags:
                    continue
                has_tagged_signals = True
                try:
                    signal = float(entry.get("signal", 0))
                except Exception:
                    continue
                decay = _compute_feedback_decay(entry.get("timestamp"))
                apply_feedback(rebuild_adj, tags, signal * decay)

            data["tag_adjustments"] = rebuild_adj if has_tagged_signals else clean_adj
            data["game_signals"] = raw_signals
            return data
        except Exception:
            LOGGER.warning("No se pudo leer feedback_profile.json", exc_info=True)
    return {"tag_adjustments": {}, "game_signals": {}, "version": 1}


def _save_feedback_profile(data: dict) -> None:
    _DATA_DIR.mkdir(exist_ok=True)
    with open(_DATA_DIR / "feedback_profile.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def apply_feedback(adjustments: dict, game_tags: list[str], signal: float) -> dict:
    """
    Ajusta un dict {tag: float} según la señal.
    Ajuste proporcional: tags ya en extremos se mueven menos.
    """
    for tag in game_tags:
        current = adjustments.get(tag, 0.0)
        adjustment = signal * (1.0 - abs(current) * 0.3)
        adjustments[tag] = max(-1.0, min(1.0, current + adjustment))
    return adjustments


def save_feedback_signal(appid: int, tags: list[str], signal: float, reason: str) -> None:
    """
    Registra una señal de feedback para un juego y actualiza tag_adjustments.
    Fire-and-forget: no lanza excepciones al llamador.
    """
    tags = _sanitize_tag_list(tags)
    if not tags:
        return
    try:
        from datetime import datetime
        data = load_feedback_profile()
        data["tag_adjustments"] = apply_feedback(data["tag_adjustments"], tags, signal)
        data["game_signals"][str(int(appid))] = {
            "signal":    round(signal, 2),
            "reason":    reason,
            "timestamp": datetime.now().strftime("%Y-%m-%d"),
            "tags":      tags,
        }
        _save_feedback_profile(data)
    except Exception:
        LOGGER.warning("No se pudo guardar feedback signal para appid=%s", appid, exc_info=True)


def build_ratings_profile(games: list[dict], ratings: dict) -> dict[str, float]:
    """
    Construye un vector de ajuste de tags a partir de los ratings explícitos.

    Mapeo: 1★→-1.0  2★→-0.5  3★→0.0 (neutro)  4★→+0.6  5★→+1.0
    El ajuste usa saturación proporcional para evitar extremos por pocos ratings.
    Retorna {tag: float} en [-1.0, +1.0], normalizado por el máximo absoluto.
    """
    if not ratings:
        return {}

    games_by_id = {str(g["appid"]): g for g in games}
    adj: dict[str, float] = {}

    for appid_str, rdata in ratings.items():
        try:
            rating = int(round(float(rdata.get("rating", 3))))
        except Exception:
            continue
        signal = _RATING_TO_SIGNAL.get(rating, 0.0)
        if signal == 0.0:
            continue   # rating neutro, no contribuye

        game = games_by_id.get(str(appid_str))
        if not game:
            continue
        tags = game.get("tags") or game.get("genres", [])
        if not tags:
            continue

        confidence = 0.3 + abs(signal) * 0.7
        for tag in tags:
            current = adj.get(tag, 0.0)
            delta = signal * confidence * (1.0 - abs(current) * 0.3)
            adj[tag] = max(-1.0, min(1.0, current + delta))

    if not adj:
        return {}
    max_abs = max(abs(v) for v in adj.values()) or 1.0
    return {tag: v / max_abs for tag, v in adj.items()}


def build_effective_profile(
    games: list[dict],
    ratings: dict,
    feedback_adjustments: dict[str, float],
    half_life_months: float = 12.0,
    profile_weights: dict | None = None,
) -> dict[str, float]:
    """
    Combina tres capas de señal en un perfil efectivo normalizado:
      50% historial de juego con decay temporal (base)
      30% ratings explícitos del usuario
      20% feedback implícito acumulado

    Tags con valor efectivo final < −SUPPRESSED_TAG_THRESHOLD quedan marcados
    con valor negativo en el dict — el llamador puede consultarlos para penalizar
    candidatos usando get_suppressed_tags().
    """
    pw = profile_weights or PROFILE_WEIGHTS
    w_base     = pw.get("base",     0.50)
    w_ratings  = pw.get("ratings",  0.30)
    w_feedback = pw.get("feedback", 0.20)

    played = [g for g in games if g.get("playtime_hours", 0) > 2] or games
    base_profile    = build_user_profile_with_decay(played, half_life_months)
    ratings_profile = build_ratings_profile(games, ratings)

    all_tags = set(base_profile) | set(ratings_profile) | set(feedback_adjustments)
    result: dict[str, float] = {}
    for tag in all_tags:
        val = (
            base_profile.get(tag, 0.0)       * w_base     +
            ratings_profile.get(tag, 0.0)    * w_ratings  +
            feedback_adjustments.get(tag, 0.0) * w_feedback
        )
        if abs(val) >= 0.02:   # descartar ruido
            result[tag] = round(val, 4)
    return result


def _neutral_metacritic(owned_games: list[dict]) -> float:
    """Valor neutral basado en mediana del historial; fallback 0.5."""
    scores = [float(g.get("metacritic", 0)) for g in owned_games if g.get("metacritic") is not None]
    if not scores:
        return 0.5
    scores.sort()
    mid = len(scores) // 2
    if len(scores) % 2 == 1:
        med = scores[mid]
    else:
        med = (scores[mid - 1] + scores[mid]) / 2
    return max(min(med / 100.0, 1.0), 0.0)


def get_suppressed_tags(effective_profile: dict[str, float]) -> set[str]:
    """Tags cuyo valor efectivo está por debajo del umbral de supresión."""
    return {tag for tag, val in effective_profile.items() if val <= SUPPRESSED_TAG_THRESHOLD}


# ─── Texto explicativo de recomendaciones ────────────────────────────────────

def _estimate_tag_hours(tag: str, games: list[dict]) -> float:
    """Horas totales jugadas en juegos que contienen ese tag."""
    return sum(
        g.get("playtime_hours", 0)
        for g in games
        if tag in (g.get("tags") or g.get("genres", []))
    )


def _find_similar_rated(game: dict, owned_games: list[dict], ratings: dict) -> dict | None:
    """Devuelve metadata del juego propio mejor valorado que más comparte tags útiles."""
    target_labels = _informative_labels(game)
    game_core = set(_core_labels(game))
    if not target_labels:
        return None
    index_map = {t: i for i, t in enumerate(target_labels)}
    total_weight = sum(2.0 if t in game_core else 0.5 for t in target_labels)
    if total_weight <= 0:
        return None
    best: tuple[float, int, str, list[str]] | None = None   # (score, rating, name, shared_tags)
    for g in owned_games:
        r = ratings.get(str(g["appid"]))
        if not r or float(r["rating"]) < 4:
            continue
        other_labels = set(_informative_labels(g))
        if not other_labels:
            continue
        other_core = set(_core_labels(g))
        shared = [t for t in target_labels if t in other_labels]
        if not shared:
            continue
        shared_weights: list[tuple[str, float]] = []
        for tag in shared:
            weight = 2.0 if tag in game_core else 0.5
            if tag in other_core:
                weight += 0.5
            shared_weights.append((tag, weight))
        shared_weight = sum(w for _, w in shared_weights)
        score = shared_weight / total_weight
        rating_int = int(round(float(r["rating"])))
        if best is None or score > best[0] or (score == best[0] and rating_int > best[1]):
            shared_weights.sort(key=lambda x: (-x[1], index_map.get(x[0], 999)))
            shared_tags = [t for t, _ in shared_weights[:5]]
            best = (score, rating_int, g.get("name", ""), shared_tags)
    if not best:
        return None
    return {"name": best[2], "rating": best[1], "shared_tags": best[3]}


def generate_retomar_reason(game: dict) -> str:
    """Frase corta explicando por qué retomar un juego de la biblioteca."""
    hours = game.get("playtime_hours", 0)
    if hours < 0.5:
        return "Nunca lo abriste — está en tu biblioteca sin jugar."
    if hours < 2:
        return f"Solo jugaste {hours:.1f}h. Todavía no le diste una oportunidad real."
    return f"Jugaste {hours:.1f}h pero no lo retomaste en un tiempo."


def generate_reason_text(
    game: dict,
    score_breakdown: dict,
    user_profile: dict,
    ratings: dict,
    owned_games: list[dict],
) -> str:
    """
    Genera 1-2 frases explicando por qué se recomienda un juego.
    Nunca lanza excepción — usa fallback silencioso si faltan datos.
    """
    try:
        game_tags  = _labels(game)
        game_tags_set = set(game_tags)
        aff        = score_breakdown.get("affinity", {}).get("raw", 0)
        metacritic = game.get("metacritic") or 0
        suppressed = score_breakdown.get("suppressed_tag_penalty", False)
        variety    = score_breakdown.get("variety", {}).get("raw", 1.0)
        trend_raw  = score_breakdown.get("trend", {}).get("raw", 0.0)

        # Caso 1: tag suprimido — decirlo explícitamente
        if suppressed:
            bad = [t for t in game_tags if user_profile.get(t, 0) < -0.4][:2]
            bad_str = ", ".join(bad) if bad else "algunos tags"
            return (f"Aparece por popularidad general, pero tiene tags que "
                    f"penalizás ({bad_str}). El score fue reducido por tus preferencias.")

        # Caso 2: afinidad fuerte
        if aff > 0.65:
            top_match = sorted(
                [t for t in game_tags if user_profile.get(t, 0) > 0.3],
                key=lambda t: user_profile.get(t, 0), reverse=True
            )[:2]
            similar = _find_similar_rated(game, owned_games, ratings)
            parts = []
            if top_match:
                hrs = _estimate_tag_hours(top_match[0], owned_games)
                if hrs > 50:
                    parts.append(f"jugaste {int(hrs)}h de {top_match[0]}")
                else:
                    parts.append(f"comparte tus tags más jugados ({', '.join(top_match)})")
            base = ("Recomendado porque " + " y ".join(parts) + ".") if parts else "Buena afinidad con tu perfil."
            if similar:
                stars = "★" * similar["rating"]
                base += f" Similar a {similar['name']} que valoraste con {stars}."
            return base

        # Caso 3: tendencia reciente fuerte
        if trend_raw > 0.5 and game_tags:
            top_tag = max(game_tags_set, key=lambda t: user_profile.get(t, 0), default="")
            return (f"Estás jugando mucho {top_tag} últimamente — "
                    f"este encaja bien con tu actividad reciente.")

        # Caso 4: metacritic alto con afinidad media
        if metacritic >= 85 and aff < 0.5:
            if variety == 1.0:
                return (f"Recomendado por su valoración ({metacritic} Metacritic) "
                        f"y como juego de variedad — tus últimas recomendaciones "
                        f"fueron mayormente del mismo género.")
            return f"Recomendado principalmente por su alta valoración ({metacritic} Metacritic)."

        # Fallback
        top_tag = max(game_tags_set, key=lambda t: user_profile.get(t, 0), default="")
        return ("Recomendado por compatibilidad con tu perfil" +
                (f", especialmente el tag {top_tag}." if top_tag else "."))
    except Exception:
        LOGGER.warning("generate_reason_text falló para appid=%s", game.get("appid"), exc_info=True)
        return "Recomendado por compatibilidad con tu perfil."


# ─── Función principal ────────────────────────────────────────────────────────

def recommend(
    owned_games:        list[dict],
    store_catalog:      list[dict],
    ratings:            dict,
    mode:               str   = "retomar",   # "retomar" | "comprar"
    profile:            str   = "balanced",  # "balanced" | "relax" | "explore" | "value"
    custom_weights:     dict  = None,        # {"w1": 0.4, "w2": 0.3, "w3": 0.15, "w4": 0.15}
    n:                  int   = 20,
    candidate_appids:   set   = None,        # restringe candidatos (solo mode=retomar)
    not_interested_ids: set   = None,
    half_life_months:   float = 12.0,        # decay temporal del perfil
    sub_profile_name:   str   = "",
) -> list[dict]:
    """
    Retorna dict {"results": list[dict], "meta": dict}.
    Cada juego en results incluye:
      - todos los campos originales
      - 'score': float 0–1 normalizado al máximo del lote
      - 'score_raw': score absoluto antes de normalización
      - 'score_pct': int 0–100 para la UI
      - 'score_breakdown': detalle por componente (raw, weight, contribution)
      - 'mode': "retomar" | "comprar"
    """
    if not owned_games:
        return {"results": [], "meta": {"total_library": 0, "candidates": 0, "returned": 0}}

    weights = custom_weights or PROFILES.get(profile, PROFILES["balanced"])
    w1 = weights.get("w1", 0.40)
    w2 = weights.get("w2", 0.30)
    w3 = weights.get("w3", 0.15)
    w4 = weights.get("w4", 0.15)

    # ── Feedback implícito (compartido por ambos modos) ───────────────────────
    _feedback = load_feedback_profile()
    _feedback_adj = _feedback.get("tag_adjustments", {})
    sub_profiles = get_sub_profiles(owned_games, ratings)
    _sub = None
    manual_sub = False
    if sub_profile_name:
        _sub = next((p for p in sub_profiles if p.get("name") == sub_profile_name), None)
        if _sub:
            _sub = {"name": _sub.get("name"), "label": _sub.get("label"), "tags": _sub.get("tags", [])}
            manual_sub = True
    if _sub is None:
        _sub = detect_active_sub_profile(owned_games, sub_profiles)
        manual_sub = False if _sub else False

    # ── Modo A: Retomar ───────────────────────────────────────────────────────
    if mode == "retomar":
        u_profile = build_effective_profile(owned_games, ratings, _feedback_adj, half_life_months)
        sub_boost = SUB_PROFILE_BOOST_MANUAL if manual_sub else SUB_PROFILE_BOOST
        u_profile = apply_sub_profile_bias(u_profile, _sub["tags"] if _sub else [], sub_boost)
        sub_weight = SUB_PROFILE_MATCH_WEIGHT_MANUAL if manual_sub else SUB_PROFILE_MATCH_WEIGHT
        core_weight = SUB_PROFILE_CORE_MATCH_WEIGHT_MANUAL if manual_sub else SUB_PROFILE_CORE_MATCH_WEIGHT
        noncore_weight = SUB_PROFILE_NONCORE_MATCH_WEIGHT_MANUAL if manual_sub else SUB_PROFILE_NONCORE_MATCH_WEIGHT
        trend_vec = build_trend_vector(owned_games)
        neutral_mc = _neutral_metacritic(owned_games)

        max_hours = RETOMAR_MAX_HOURS_MANUAL_SUB if manual_sub else RETOMAR_MAX_HOURS
        candidates = []
        for g in owned_games:
            if g.get("playtime_hours", 0) > max_hours:
                continue
            if candidate_appids is not None and g["appid"] not in candidate_appids:
                continue
            if _sub and _sub.get("tags"):
                core_matches, _ = sub_profile_core_stats(g, _sub["tags"])
                if core_matches < SUB_PROFILE_CORE_MATCH_MIN:
                    continue
            candidates.append(g)

        scored: list[dict] = []
        for g in candidates:
            aff  = tag_overlap(_labels(g), u_profile)
            rat  = user_rating_score(g, owned_games, ratings)
            mc   = (g["metacritic"] / 100) if g.get("metacritic") is not None else neutral_mc
            tend = trend_score(g, trend_vec)
            profile_fit = profile_fit_score(g, profile, u_profile, mc, rat, tend)
            profile_fit_weight = PROFILE_FIT_WEIGHT.get(profile, 0.0)

            # Fix 1: renormalizar pesos si rating no tiene datos
            has_rating = rat is not None
            if has_rating:
                w1_e, w2_e, w3_e, w4_e = w1, w2, w3, w4
            else:
                denom = (1 - w2) if w2 < 1 else 1.0
                w1_e, w2_e, w3_e, w4_e = w1/denom, 0.0, w3/denom, w4/denom

            sub_match = sub_profile_match_score(g, _sub["tags"]) if _sub else 0.0
            core_matches, noncore_matches = sub_profile_core_stats(g, _sub["tags"]) if _sub else (0, 0)
            score_raw = (
                aff*w1_e
                + (rat or 0)*w2_e
                + mc*w3_e
                + tend*w4_e
                + sub_match*sub_weight
                + core_matches*core_weight
                + noncore_matches*noncore_weight
                + profile_fit*profile_fit_weight
            )

            entry = dict(g)
            entry["score_raw"] = score_raw
            entry["score_breakdown"] = {
                "affinity":   {
                    "raw": round(aff, 3), "weight": round(w1_e, 3),
                    "contribution": round(aff * w1_e, 3),
                },
                "rating":     {
                    "raw": round(rat, 3) if has_rating else None,
                    "weight": round(w2_e, 3),
                    "contribution": round((rat or 0) * w2_e, 3),
                    "excluded": not has_rating,
                },
                "metacritic": {
                    "raw": round(mc, 3), "weight": round(w3_e, 3),
                    "contribution": round(mc * w3_e, 3),
                },
                "trend":      {
                    "raw": round(tend, 3), "weight": round(w4_e, 3),
                    "contribution": round(tend * w4_e, 3),
                },
                "sub_profile": {
                    "raw": round(sub_match, 3),
                    "weight": round(sub_weight, 3),
                    "contribution": round(sub_match * sub_weight, 3),
                },
                "sub_profile_core": {
                    "raw": core_matches,
                    "weight": round(core_weight, 3),
                    "contribution": round(core_matches * core_weight, 3),
                },
                "sub_profile_noncore": {
                    "raw": noncore_matches,
                    "weight": round(noncore_weight, 3),
                    "contribution": round(noncore_matches * noncore_weight, 3),
                },
                "profile_fit": {
                    "raw": round(profile_fit, 3),
                    "weight": round(profile_fit_weight, 3),
                    "contribution": round(profile_fit * profile_fit_weight, 3),
                    "excluded": profile_fit_weight <= 0,
                },
                "top_matching_tags": _top_matching_tags(g, u_profile, limit=4),
                "score_raw":        round(score_raw, 4),
                "score_normalized": None,   # se rellena tras normalizar el lote
            }
            entry["mode"] = "retomar"
            similar = _find_similar_rated(g, owned_games, ratings)
            entry["score_breakdown"]["similar_rated_game"] = similar
            entry["reason_text"] = generate_retomar_reason(g)
            scored.append(entry)

        # Fix 4: normalizar scores por el máximo del lote
        if scored:
            max_raw = max(e["score_raw"] for e in scored) or 1.0
            for entry in scored:
                norm = entry["score_raw"] / max_raw
                entry["score"]     = round(norm, 4)
                entry["score_pct"] = round(norm * 100)
                entry["score_breakdown"]["score_normalized"] = round(norm, 4)

        scored.sort(key=lambda x: x["score"], reverse=True)

        meta = {
            "total_library":      len(owned_games),
            "candidates":         len(candidates),
            "returned":           min(n, len(scored)),
            "active_sub_profile": _sub["name"]  if _sub else None,
            "active_sub_label":   _sub["label"] if _sub else None,
            "active_sub_tags":    _sub["tags"]  if _sub else [],
            "candidate_hours_limit": max_hours,
        }
        return {"results": scored[:n], "meta": meta}

    # ── Modo B: Comprar ───────────────────────────────────────────────────────
    owned_ids    = {g["appid"] for g in owned_games}
    u_profile    = build_effective_profile(owned_games, ratings, _feedback_adj, half_life_months)
    sub_boost = SUB_PROFILE_BOOST_MANUAL if manual_sub else SUB_PROFILE_BOOST
    u_profile    = apply_sub_profile_bias(u_profile, _sub["tags"] if _sub else [], sub_boost)
    sub_weight = SUB_PROFILE_MATCH_WEIGHT_MANUAL if manual_sub else SUB_PROFILE_MATCH_WEIGHT
    core_weight = SUB_PROFILE_CORE_MATCH_WEIGHT_MANUAL if manual_sub else SUB_PROFILE_CORE_MATCH_WEIGHT
    noncore_weight = SUB_PROFILE_NONCORE_MATCH_WEIGHT_MANUAL if manual_sub else SUB_PROFILE_NONCORE_MATCH_WEIGHT
    suppressed   = get_suppressed_tags(u_profile)
    trend_vec    = build_trend_vector(owned_games)
    total_catalog = len(store_catalog)
    ignored_ids = {int(aid) for aid in (not_interested_ids or set())}
    ignored_games = [g for g in store_catalog if int(g.get("appid", 0)) in ignored_ids]

    # Pre-scoring con enfoque personal: afinidad + ratings + calidad + tendencia.
    pre: list[dict] = []
    for c in store_catalog:
        if c["appid"] in owned_ids:
            continue
        if should_skip_purchase_candidate(c):
            continue
        aff   = tag_overlap(_labels(c), u_profile)
        if aff < PURCHASE_MIN_AFFINITY:
            continue
        rat   = user_rating_score(c, owned_games, ratings)
        qual, qual_source = purchase_quality_score(c)
        trend = trend_score(c, trend_vec)
        pop   = popularity_score(c)
        dislike = disliked_label_penalty(c, owned_games, ratings)
        ignored = ignored_label_penalty(c, ignored_games)

        has_rating = rat is not None
        if has_rating:
            w1_e, w2_e, w3_e, w4_e = w1, w2, w3, w4
        else:
            denom = (1 - w2) if w2 < 1 else 1.0
            w1_e, w2_e, w3_e, w4_e = w1/denom, 0.0, w3/denom, w4/denom

        sub_match = sub_profile_match_score(c, _sub["tags"]) if _sub else 0.0
        core_matches, noncore_matches = sub_profile_core_stats(c, _sub["tags"]) if _sub else (0, 0)
        base = (
            aff*w1_e
            + (rat or 0)*w2_e
            + qual*w3_e
            + trend*w4_e
            + sub_match*sub_weight
            + core_matches*core_weight
            + noncore_matches*noncore_weight
        )

        entry = dict(c)
        entry["_base"] = base
        entry["_aff"]  = aff
        entry["_rat"]  = rat
        entry["_has_rating"] = has_rating
        entry["_w1"]   = w1_e
        entry["_w2"]   = w2_e
        entry["_w3"]   = w3_e
        entry["_w4"]   = w4_e
        entry["_qual"] = qual
        entry["_qual_source"] = qual_source
        entry["_trend"] = trend
        entry["_pop"]  = pop
        entry["_sub_match"] = sub_match
        entry["_sub_core"] = core_matches
        entry["_sub_noncore"] = noncore_matches
        entry["_dislike"] = dislike
        entry["_ignored"] = ignored
        entry["mode"]  = "comprar"
        pre.append(entry)

    pre.sort(key=lambda x: x["_base"], reverse=True)

    # Selección greedy con variedad como penalización suave y bonus menores.
    result:        list[dict] = []
    recent_labels: list[str]  = []

    for entry in pre:
        c_labels = _labels(entry)
        recently = set(recent_labels[-12:])   # 3 juegos × hasta 4 labels c/u

        variety = PURCHASE_VARIETY_PENALTY if bool(set(c_labels) & recently) else 1.0
        aff, rat = entry["_aff"], entry["_rat"]
        qual, trend, pop = entry["_qual"], entry["_trend"], entry["_pop"]
        sub_match = entry.get("_sub_match", 0.0)
        core_matches = entry.get("_sub_core", 0)
        noncore_matches = entry.get("_sub_noncore", 0)
        dislike = entry["_dislike"]
        ignored = entry["_ignored"]

        discount_pct   = entry.get("discount_pct", 0)
        discount_bonus = min(
            discount_pct / 100 * PURCHASE_DISCOUNT_BONUS_MAX,
            PURCHASE_DISCOUNT_BONUS_MAX,
        )
        popularity_bonus = pop * PURCHASE_POPULARITY_BONUS_WEIGHT

        dislike_penalty = dislike * DISLIKED_LABEL_PENALTY_WEIGHT
        ignored_penalty = ignored * IGNORED_LABEL_PENALTY_WEIGHT

        # Penalización por tag suprimido (el usuario indicó rechazo a ese tipo)
        c_labels_set = set(_labels(entry))
        has_suppressed = bool(c_labels_set & suppressed)
        base_score = entry["_base"] * variety + popularity_bonus + discount_bonus - dislike_penalty - ignored_penalty
        score_raw = base_score * SUPPRESSED_TAG_PENALTY if has_suppressed else base_score

        entry["score_raw"] = score_raw
        entry["score_breakdown"] = {
            "affinity":   {
                "raw": round(aff, 3), "weight": round(entry["_w1"], 3),
                "contribution": round(aff * entry["_w1"], 3),
            },
            "rating":     {
                "raw": round(rat, 3) if entry["_has_rating"] else None,
                "weight": round(entry["_w2"], 3),
                "contribution": round((rat or 0) * entry["_w2"], 3),
                "excluded": not entry["_has_rating"],
            },
            "metacritic": {
                "raw": round(qual, 3), "weight": round(entry["_w3"], 3),
                "contribution": round(qual * entry["_w3"], 3),
                "source": entry["_qual_source"],
            },
            "trend":      {
                "raw": round(trend, 3), "weight": round(entry["_w4"], 3),
                "contribution": round(trend * entry["_w4"], 3),
            },
            "sub_profile": {
                "raw": round(sub_match, 3),
                "weight": round(sub_weight, 3),
                "contribution": round(sub_match * sub_weight, 3),
            },
            "sub_profile_core": {
                "raw": core_matches,
                "weight": round(core_weight, 3),
                "contribution": round(core_matches * core_weight, 3),
            },
            "sub_profile_noncore": {
                "raw": noncore_matches,
                "weight": round(noncore_weight, 3),
                "contribution": round(noncore_matches * noncore_weight, 3),
            },
            "variety":    {
                "raw": round(variety, 3),
                "weight": round(PURCHASE_POPULARITY_BONUS_WEIGHT, 3),
                "contribution": round(popularity_bonus, 3),
            },
            "discount":   {
                "pct":   discount_pct,
                "bonus": round(discount_bonus, 3),
            },
            "dislike":    {
                "raw": round(dislike, 3),
                "weight": round(DISLIKED_LABEL_PENALTY_WEIGHT, 3),
                "contribution": round(-dislike_penalty, 3),
            },
            "ignored":    {
                "raw": round(ignored, 3),
                "weight": round(IGNORED_LABEL_PENALTY_WEIGHT, 3),
                "contribution": round(-ignored_penalty, 3),
            },
            "suppressed_tag_penalty": has_suppressed,
            "top_matching_tags": _top_matching_tags(entry, u_profile, limit=3),
            "score_raw":        round(score_raw, 4),
            "score_normalized": None,
        }

        del (
            entry["_base"],
            entry["_aff"],
            entry["_rat"],
            entry["_has_rating"],
            entry["_w1"],
            entry["_w2"],
            entry["_w3"],
            entry["_w4"],
            entry["_qual"],
            entry["_qual_source"],
            entry["_trend"],
            entry["_pop"],
            entry["_sub_match"],
            entry["_sub_core"],
            entry["_sub_noncore"],
            entry["_dislike"],
            entry["_ignored"],
        )

        # Texto explicativo y juego similar valorado
        similar = _find_similar_rated(entry, owned_games, ratings)
        entry["score_breakdown"]["similar_rated_game"] = similar
        entry["reason_text"] = generate_reason_text(
            entry, entry["score_breakdown"], u_profile, ratings, owned_games
        )

        result.append(entry)
        recent_labels.extend(c_labels[:4])

        if len(result) >= n:
            break

    # Normalizar scores por el máximo del lote
    if result:
        max_raw = max(e["score_raw"] for e in result) or 1.0
        for entry in result:
            norm = entry["score_raw"] / max_raw
            entry["score"]     = round(norm, 4)
            entry["score_pct"] = round(norm * 100)
            entry["score_breakdown"]["score_normalized"] = round(norm, 4)

    result.sort(key=lambda x: x["score"], reverse=True)

    _sub = detect_active_sub_profile(owned_games, sub_profiles)
    meta = {
        "total_catalog":      total_catalog,
        "candidates_scored":  len(pre),
        "returned":           len(result),
        "active_sub_profile": _sub["name"]  if _sub else None,
        "active_sub_label":   _sub["label"] if _sub else None,
        "active_sub_tags":    _sub["tags"]  if _sub else [],
    }
    return {"results": result, "meta": meta}


# ─── NDCG — métrica de evaluación offline ────────────────────────────────────

# Mapeo de rating de usuario (1–5) a relevancia para NDCG
_NDCG_RELEVANCE = {5: 1.0, 4: 0.75, 3: 0.25, 2: 0.0, 1: 0.0}


def evaluate_ndcg(results: list[dict], ratings: dict, k: int = 10) -> dict:
    """
    Calcula NDCG@k usando los ratings explícitos del usuario como ground truth.

    Relevancia: 5★→1.0  4★→0.75  3★→0.25  2★→0.0  1★→0.0  sin rating→0.0

    Retorna:
      {
        "ndcg":          float,   # NDCG@k del ranking actual (0–1)
        "ideal_ndcg":    1.0,     # siempre 1.0 por definición
        "rated_in_top_k": int,    # cuántos de los top-k tienen rating
        "k":             int,
        "coverage":      float,   # fracción del top-k con rating
      }
    """
    def dcg(relevances: list[float]) -> float:
        return sum(
            rel / math.log2(rank + 2)
            for rank, rel in enumerate(relevances[:k])
        )

    # Relevancia real según posición en el ranking devuelto
    actual_rels = [
        _NDCG_RELEVANCE.get(
            int(round(float(ratings[str(g["appid"])]["rating"]))) if str(g["appid"]) in ratings else 0,
            0.0,
        )
        for g in results[:k]
    ]

    # Ranking ideal: top-k juegos con mayor relevancia posible
    all_rated_rels = [
        _NDCG_RELEVANCE.get(int(round(float(r["rating"]))), 0.0)
        for r in ratings.values()
        if isinstance(r, dict) and "rating" in r
    ]
    ideal_rels = sorted(all_rated_rels, reverse=True)

    actual_dcg = dcg(actual_rels)
    ideal_dcg  = dcg(ideal_rels)
    ndcg       = actual_dcg / ideal_dcg if ideal_dcg > 0 else 0.0

    rated_in_top_k = sum(1 for r in actual_rels if r > 0)

    return {
        "ndcg":            round(ndcg, 4),
        "ideal_ndcg":      1.0,
        "dcg":             round(actual_dcg, 4),
        "ideal_dcg":       round(ideal_dcg, 4),
        "rated_in_top_k":  rated_in_top_k,
        "k":               k,
        "coverage":        round(rated_in_top_k / k, 3) if k > 0 else 0.0,
    }


# ─── Entry point standalone ───────────────────────────────────────────────────

if __name__ == "__main__":
    BASE = Path(__file__).parent
    DATA = _DATA_DIR   # usa la ruta de app_paths para consistencia con la app

    def _load(path):
        if path.exists():
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        return [] if "ratings" not in path.name else {}

    games   = _load(DATA / "steam_games.json")
    catalog = _load(DATA / "store_catalog.json")
    ratings = _load(DATA / "ratings.json")

    if not games:
        print("No hay datos en data/steam_games.json. Ejecutá: py steam_fetcher.py")
        raise SystemExit(1)

    def _print_ndcg(label: str, results: list[dict], ratings: dict) -> None:
        if not ratings:
            return
        print(f"\n  {'─' * 46}")
        print(f"  NDCG (ground truth: {len(ratings)} ratings explícitos)")
        for k in (5, 10, 20):
            ev = evaluate_ndcg(results, ratings, k=k)
            bar_len = int(ev["ndcg"] * 20)
            bar = "█" * bar_len + "░" * (20 - bar_len)
            print(f"    @{k:<3} {bar}  {ev['ndcg']:.4f}"
                  f"  (cobertura top-{k}: {ev['rated_in_top_k']}/{k})")

    # ── Modo retomar ──────────────────────────────────────────────────────────
    N_RETOMAR = 50   # pedir más resultados para que NDCG tenga con qué trabajar
    print("═══ Top 10 — Jugar a continuación (retomar) ════════")
    resp_r  = recommend(games, [], ratings, mode="retomar", n=N_RETOMAR)
    retomar = resp_r["results"]
    meta_r  = resp_r["meta"]
    sub_r   = meta_r.get("active_sub_label")
    print(f"  Biblioteca: {meta_r['total_library']} juegos · candidatos: {meta_r['candidates']}"
          + (f" · modo: {sub_r}" if sub_r else ""))
    for i, g in enumerate(retomar[:10], 1):
        sb = g["score_breakdown"]
        rat_str = f"{sb['rating']['raw']:.2f}" if sb['rating']['raw'] is not None else "N/A"
        print(f"  {i:2}. {g['name']:<40} {g['score_pct']:3}%"
              f"  aff={sb['affinity']['raw']:.2f}"
              f"  rat={rat_str}"
              f"  mc={sb['metacritic']['raw']:.2f}"
              f"  trend={sb['trend']['raw']:.2f}"
              f"  raw={g['score_raw']:.3f}")
    _print_ndcg("retomar", retomar, ratings)

    # ── Modo comprar ──────────────────────────────────────────────────────────
    if catalog:
        N_COMPRAR = 50
        print("\n═══ Top 10 — Para comprar ══════════════════════════")
        resp_c  = recommend(games, catalog, ratings, mode="comprar", n=N_COMPRAR)
        comprar = resp_c["results"]
        meta_c  = resp_c["meta"]
        sub_c   = meta_c.get("active_sub_label")
        print(f"  Catálogo: {meta_c['total_catalog']} juegos · puntuados: {meta_c['candidates_scored']}"
              + (f" · modo: {sub_c}" if sub_c else ""))
        for i, g in enumerate(comprar[:10], 1):
            sb = g["score_breakdown"]
            rat_str = f"{sb['rating']['raw']:.2f}" if sb['rating']['raw'] is not None else "N/A"
            disc = f"  disc={sb['discount']['pct']}%" if sb["discount"]["pct"] > 0 else ""
            print(f"  {i:2}. {g['name']:<40} {g['score_pct']:3}%"
                  f"  aff={sb['affinity']['raw']:.2f}"
                  f"  rat={rat_str}"
                  f"  qual={sb['metacritic']['raw']:.2f}"
                  f"  trend={sb['trend']['raw']:.2f}"
                  f"{disc}"
                  f"  raw={g['score_raw']:.3f}")
        # NDCG modo comprar: solo tiene sentido si hay juegos del catálogo con rating
        # (juegos que el usuario ya tenía y están en el catálogo, o con rating previo)
        _print_ndcg("comprar", comprar, ratings)
    else:
        print("\nSin catálogo de tienda. Ejecutá: py store_fetcher.py")
