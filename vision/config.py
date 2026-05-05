from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


VISION_ROOT = Path(__file__).resolve().parent
REPO_ROOT = VISION_ROOT.parent
CONFIG_PATH = VISION_ROOT / "configs.yaml"


@lru_cache(maxsize=1)
def load_config() -> dict[str, Any]:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}


def get_config(*keys: str, default: Any = None) -> Any:
    current: Any = load_config()
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def resolve_path(value: str | Path | None) -> Path | None:
    if value in {None, ""}:
        return None
    path = Path(value)
    return path if path.is_absolute() else REPO_ROOT / path


def require_path(value: str | Path) -> Path:
    path = resolve_path(value)
    assert path is not None
    return path
