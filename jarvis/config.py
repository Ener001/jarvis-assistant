"""Configuration loading: package defaults deep-merged with the user's config.yaml."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import yaml

PKG_DIR = Path(__file__).resolve().parent
ROOT_DIR = PKG_DIR.parent
DEFAULT_PATH = PKG_DIR / "config.default.yaml"
USER_PATH = Path(os.environ.get("JARVIS_CONFIG", ROOT_DIR / "config.yaml"))
LOG_DIR = ROOT_DIR / "logs"


class Cfg(dict):
    """dict with attribute access (cfg.llm.model)."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError as e:
            raise AttributeError(key) from e


def _wrap(obj):
    if isinstance(obj, dict):
        return Cfg({k: _wrap(v) for k, v in obj.items()})
    if isinstance(obj, list):
        return [_wrap(v) for v in obj]
    return obj


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load_config() -> Cfg:
    defaults = yaml.safe_load(DEFAULT_PATH.read_text("utf-8"))
    if not USER_PATH.exists():
        shutil.copy(DEFAULT_PATH, USER_PATH)
    user = yaml.safe_load(USER_PATH.read_text("utf-8")) or {}
    LOG_DIR.mkdir(exist_ok=True)
    return _wrap(_merge(defaults, user))
