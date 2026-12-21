"""Lightweight zero-dependency loader for ``backend/.env``."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def load_env_file(path: Path | None = None) -> bool:
    """Load key=value pairs from a .env file into ``os.environ`` without overwriting existing keys."""
    env_path = path if path is not None else DEFAULT_ENV_PATH
    if not env_path.is_file():
        return False

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
    return True
