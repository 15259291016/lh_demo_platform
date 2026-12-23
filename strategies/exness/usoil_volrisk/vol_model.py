# -*- coding: utf-8 -*-
"""线性模型推理：StandardScaler + LogisticRegression / Ridge。

与 MQL5 的 `ModelPredict` 逐行对应（顺序累加，不用 numpy 点积），
因此与 EA 实盘输出在浮点末位上一致。

模型参数从同目录 `model_params.json` 读取，不依赖 sklearn 运行时：
模型是线性的，系数即全部信息，运行时只需要 json + math。这样也避免了
"训练环境 sklearn 版本与线上不同导致预测漂移"这类事故。
"""
from __future__ import annotations

import json
from math import exp
from pathlib import Path
from typing import Any, Sequence

from features import N_FEATURES

_DEFAULT_PARAMS = Path(__file__).resolve().parent / "model_params.json"


class VolModel:
    """波动率模型：p_high_vol（高波动概率）与 range_raw（未来 15 根区间幅度）。"""

    def __init__(self, params: dict[str, Any], source: str = "") -> None:
        self.source = source
        self.symbol = str(params["symbol"])
        self.timeframe = str(params["timeframe"])
        self.atr_period = int(params["atr_period"])
        self.horizon_bars = int(params["horizon_bars"])
        self.min_bars = int(params.get("min_bars", 240))
        self.n_features = int(params["n_features"])
        self.mean = [float(v) for v in params["scaler_mean"]]
        self.scale = [float(v) for v in params["scaler_scale"]]
        self.logit_coef = [float(v) for v in params["logit_coef"]]
        self.logit_intercept = float(params["logit_intercept"])
        self.ridge_coef = [float(v) for v in params["ridge_coef"]]
        self.ridge_intercept = float(params["ridge_intercept"])
        self.bias_ratio = float(params["range_bias_ratio"])
        self.calibration = list(params.get("calibration") or [])
        self.test_auc = float(params.get("test_auc", 0.0))
        self.test_r2 = float(params.get("test_r2", 0.0))
        self.train_from = str(params.get("train_from", ""))
        self.train_to = str(params.get("train_to", ""))
        self.test_from = str(params.get("test_from", ""))
        self.test_to = str(params.get("test_to", ""))

        for name, arr in (("scaler_mean", self.mean), ("scaler_scale", self.scale),
                          ("logit_coef", self.logit_coef), ("ridge_coef", self.ridge_coef)):
            if len(arr) != self.n_features:
                raise ValueError(f"{name} 长度 {len(arr)} != n_features {self.n_features}")
        if self.n_features != N_FEATURES:
            raise ValueError(f"模型特征数 {self.n_features} 与 features.N_FEATURES "
                             f"{N_FEATURES} 不一致：必须用当前 features.py 重新训练")

    @classmethod
    def load(cls, path: str | Path | None = None) -> "VolModel":
        p = Path(path) if path else _DEFAULT_PARAMS
        if not p.is_file():
            raise FileNotFoundError(f"模型参数文件不存在: {p}")
        with p.open("r", encoding="utf-8") as f:
            params = json.load(f)
        return cls(params, source=str(p))

    def predict(self, feat: Sequence[float]) -> tuple[float, float]:
        """返回 (p_high_vol, range_raw)。顺序累加，与 EA 的 ModelPredict 一致。"""
        if len(feat) != self.n_features:
            raise ValueError(f"特征维度 {len(feat)} != {self.n_features}")
        logit = self.logit_intercept
        rg = self.ridge_intercept
        for i in range(self.n_features):
            z = (float(feat[i]) - self.mean[i]) / self.scale[i]
            logit += self.logit_coef[i] * z
            rg += self.ridge_coef[i] * z
        p_high = 1.0 / (1.0 + exp(-logit))
        return p_high, rg

    def range_calibrated(self, range_raw: float) -> float:
        """区间幅度去偏差：预测需除以偏差比才无偏。"""
        return range_raw / self.bias_ratio

    def calibrated_high_vol(self, p: float) -> float:
        """按校准表查实际高波动频率。**仅展示用，不参与任何决策**。

        落在表外返回 -1.0（EA 侧同样返回 -1）。
        """
        for row in self.calibration:
            if float(row["p_lo"]) <= p <= float(row["p_hi"]):
                return float(row["actual_high_vol"])
        return -1.0
