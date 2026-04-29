"""
retomar_service.py
------------------
Servicio dedicado para recomendaciones de "Jugar a continuación".
Mantiene el flujo separado del modo comprar y no realiza llamadas a la Store.
"""

from __future__ import annotations

from typing import Iterable

from recommender import recommend


def run_retomar(
    games: list[dict],
    ratings: dict,
    list_id: str | None = None,
    list_assignments: dict | None = None,
    n: int = 40,
    profile: str = "balanced",
    custom_weights: dict | None = None,
    half_life_months: float = 12.0,
    sub_profile_name: str = "",
) -> dict:
    """
    Ejecuta recomendaciones de biblioteca (retomar).
    `list_assignments` debe ser {appid: [list_id, ...]} si se usa list_id.
    """
    candidate_appids = None
    if list_id and list_assignments:
        candidate_appids = {
            int(appid)
            for appid, lids in list_assignments.items()
            if str(list_id) in (lids if isinstance(lids, list) else [lids])
        }

    return recommend(
        games,
        [],
        ratings,
        mode="retomar",
        profile=str(profile),
        custom_weights=custom_weights,
        n=int(n),
        candidate_appids=candidate_appids,
        half_life_months=float(half_life_months),
        sub_profile_name=str(sub_profile_name or ""),
    )
