"""Configuration loading from .env files and environment variables."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

from .errors import ConfigError
from .models import AIConfig

DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_DEFAULT_MODEL = "deepseek-v4-flash"


def load_env_file(path: Path | str = ".env") -> dict[str, str]:
    """Parse a dotenv file into a dict. Missing files return empty dict."""
    env_path = Path(path)
    if not env_path.exists():
        return {}

    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def merged_env(dotenv_path: Path | str = ".env") -> dict[str, str]:
    """Load .env file and merge with OS environment (OS takes precedence)."""
    merged = load_env_file(dotenv_path)
    merged.update(os.environ)
    return merged


def load_ai_config(env: Mapping[str, str] | None = None) -> AIConfig:
    """Build AIConfig from environment variables."""
    source = os.environ if env is None else env
    api_key = source.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise ConfigError(
            "Missing DEEPSEEK_API_KEY. Add DEEPSEEK_API_KEY=sk-... to .env or your shell environment."
        )

    model = source.get("DEEPSEEK_MODEL", DEEPSEEK_DEFAULT_MODEL).strip() or DEEPSEEK_DEFAULT_MODEL
    base_url = source.get("DEEPSEEK_BASE_URL", DEEPSEEK_DEFAULT_BASE_URL).strip()
    base_url = (base_url or DEEPSEEK_DEFAULT_BASE_URL).rstrip("/")
    return AIConfig(api_key=api_key, model=model, base_url=base_url)
