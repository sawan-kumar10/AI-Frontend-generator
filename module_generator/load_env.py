"""
Load app/.env into os.environ (stdlib only). Does not override existing env vars.
Called at startup by the orchestrator and cli so Python picks up keys without
manual export when .env is used.
"""

from __future__ import annotations
import os
from pathlib import Path


def load_dotenv() -> None:
    # app/.env — two levels up from this file (module_generator/load_env.py)
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        if not key:
            continue
        if not os.environ.get(key):
            os.environ[key] = value
