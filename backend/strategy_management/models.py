"""Strategy catalog contracts and input validation."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Type

from pydantic import BaseModel, ValidationError


@dataclass(frozen=True)
class StrategySpec:
    """Static, trusted registration record. Scripts are never supplied by HTTP clients."""
    strategy_id: str
    platform: str
    name: str
    description: str
    engine: str
    script: Path
    cwd: Path
    settings_section: str | None = None
    config_model: Type[BaseModel] | None = None


class StrategyRegistry:
    PLATFORMS = {"binance", "exness"}
    ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

    def __init__(self, platform: str, project_root: str | Path, specs: list[StrategySpec]):
        if platform not in self.PLATFORMS:
            raise ValueError(f"未知策略平台: {platform}")
        self.platform = platform
        self.project_root = Path(project_root).resolve()
        self._specs: dict[str, StrategySpec] = {}
        for spec in specs:
            self._validate_spec(spec)
            if spec.strategy_id in self._specs:
                raise ValueError(f"策略 ID 重复: {platform}.{spec.strategy_id}")
            self._specs[spec.strategy_id] = spec

    def _validate_spec(self, spec: StrategySpec) -> None:
        if spec.platform != self.platform:
            raise ValueError(f"{spec.strategy_id} 属于 {spec.platform}，不能注册到 {self.platform}")
        if not self.ID_PATTERN.fullmatch(spec.strategy_id):
            raise ValueError(f"策略 ID 格式无效: {spec.strategy_id}")
        script = spec.script.resolve()
        cwd = spec.cwd.resolve()
        allowed_root = (self.project_root / "strategies").resolve()
        if not script.is_relative_to(allowed_root) or not cwd.is_relative_to(allowed_root):
            raise ValueError(f"策略入口必须位于项目 strategies/ 目录内: {spec.strategy_id}")
        if not script.is_file():
            raise ValueError(f"策略入口不存在: {script}")
        if not cwd.is_dir():
            raise ValueError(f"策略工作目录不存在: {cwd}")
        if spec.config_model is not None and not issubclass(spec.config_model, BaseModel):
            raise TypeError(f"{spec.strategy_id}.config_model 必须是 Pydantic BaseModel")

    def get(self, strategy_id: str) -> StrategySpec:
        try:
            return self._specs[strategy_id]
        except KeyError as exc:
            raise KeyError(f"未知 {self.platform} 策略: {strategy_id}") from exc

    def process_definitions(self) -> dict[str, dict[str, Path]]:
        return {
            key: {"script": spec.script, "cwd": spec.cwd}
            for key, spec in self._specs.items()
        }

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "strategy_id": spec.strategy_id,
                "qualified_id": f"{self.platform}.{spec.strategy_id}",
                "platform": spec.platform,
                "name": spec.name,
                "description": spec.description,
                "engine": spec.engine,
                "settings_section": spec.settings_section,
                "configurable": spec.config_model is not None,
                "config_schema": spec.config_model.model_json_schema() if spec.config_model else None,
            }
            for spec in self._specs.values()
        ]

    def validate_config(self, strategy_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        spec = self.get(strategy_id)
        if spec.config_model is None:
            raise RuntimeError(f"{self.platform}.{strategy_id} 尚未声明在线配置 schema")
        model = spec.config_model.model_validate(payload)
        return model.model_dump(mode="json")
