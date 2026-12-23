"""Read and persist offline Gold Trend Pullback research parameters."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from strategies.exness.gold_trend_pullback.config import (
    DEFAULT_CONFIG_PATH,
    GoldTrendPullbackConfig,
    load_config,
)


def get_config() -> dict[str, Any]:
    return load_config(DEFAULT_CONFIG_PATH).model_dump(mode="json")


def save_config(payload: dict[str, Any]) -> dict[str, Any]:
    validated = GoldTrendPullbackConfig.model_validate(payload)
    path = DEFAULT_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".gold_trend_pullback_", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output_file:
            json.dump(validated.model_dump(mode="json"), output_file, ensure_ascii=False, indent=2)
            output_file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)
    return validated.model_dump(mode="json")
