"""Configuration loader using only Python standard library."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse a .env file into a dictionary without external dependencies."""
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        elif "#" in val:
            # Strip inline comments only when unquoted and preceded by whitespace.
            parts = val.split(" #", 1)
            val = parts[0].strip()
        values[key] = val
    return values


def _get_int(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(slots=True)
class AppConfig:
    """Application runtime configuration."""

    base_dir: Path
    db_path: Path
    profile_path: Path

    serper_api_key: str = ""
    serper_maps_url: str = "https://google.serper.dev/maps"

    llm_provider: str = "openai"
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"

    gmail_address: str = ""
    gmail_app_password: str = ""
    sender_name: str = ""
    sender_company: str = ""

    min_score_for_draft: int = 60
    followup_days_1: int = 4
    followup_days_2: int = 7
    max_followups: int = 2
    crawl_timeout: int = 12
    http_timeout: int = 30

    profile: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(
        cls,
        base_dir: str | Path | None = None,
        env_file: str | Path | None = None,
    ) -> "AppConfig":
        """Load configuration from .env, environment variables, and profile.json."""
        root = Path(base_dir) if base_dir else Path.cwd()
        dotenv_path = Path(env_file) if env_file else root / ".env"
        file_env = parse_dotenv(dotenv_path)

        # Environment variables take precedence over .env file values.
        merged: dict[str, str] = {**file_env}
        for k, v in os.environ.items():
            merged[k] = v

        db_rel = merged.get("DB_PATH", "data/leads.db")
        db_path = Path(db_rel) if Path(db_rel).is_absolute() else root / db_rel

        prof_rel = merged.get("PROFILE_PATH", "profile.json")
        profile_path = Path(prof_rel) if Path(prof_rel).is_absolute() else root / prof_rel

        profile: dict[str, Any] = {}
        if profile_path.exists():
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
        elif (root / "profile.example.json").exists():
            profile = json.loads((root / "profile.example.json").read_text(encoding="utf-8"))

        return cls(
            base_dir=root,
            db_path=db_path,
            profile_path=profile_path,
            serper_api_key=merged.get("SERPER_API_KEY", "").strip(),
            serper_maps_url=merged.get("SERPER_MAPS_URL", "https://google.serper.dev/maps").strip(),
            llm_provider=merged.get("LLM_PROVIDER", "openai").strip().lower(),
            llm_base_url=merged.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/"),
            llm_api_key=merged.get("LLM_API_KEY", "").strip(),
            llm_model=merged.get("LLM_MODEL", "deepseek-chat").strip(),
            gmail_address=merged.get("GMAIL_ADDRESS", "").strip(),
            gmail_app_password=merged.get("GMAIL_APP_PASSWORD", "").strip().replace(" ", ""),
            sender_name=merged.get("SENDER_NAME", "").strip(),
            sender_company=merged.get("SENDER_COMPANY", "").strip(),
            min_score_for_draft=_get_int(merged, "MIN_SCORE_FOR_DRAFT", 60),
            followup_days_1=_get_int(merged, "FOLLOWUP_DAYS_1", 4),
            followup_days_2=_get_int(merged, "FOLLOWUP_DAYS_2", 7),
            max_followups=_get_int(merged, "MAX_FOLLOWUPS", 2),
            crawl_timeout=_get_int(merged, "CRAWL_TIMEOUT", 12),
            http_timeout=_get_int(merged, "HTTP_TIMEOUT", 30),
            profile=profile,
        )
