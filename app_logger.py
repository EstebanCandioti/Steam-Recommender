import logging
from logging.handlers import RotatingFileHandler

from app_paths import DATA_DIR, ensure_app_dirs, migrate_legacy_data

migrate_legacy_data()
ensure_app_dirs()

_CACHE: dict[str, logging.Logger] = {}


def get_logger(name: str) -> logging.Logger:
    cached = _CACHE.get(name)
    if cached:
        return cached

    logger = logging.getLogger(f"steam_recommender.{name}")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        handler = RotatingFileHandler(
            DATA_DIR / "app.log",
            maxBytes=512_000,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        ))
        logger.addHandler(handler)

    _CACHE[name] = logger
    return logger
