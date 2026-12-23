# -*- coding: utf-8 -*-
"""预测器：把「未来 horizon 分钟是拉升/洗盘/下跌」抽象成一个可替换组件。

设计要点
--------
1. 线上策略只认 Prediction，不关心背后是占位规则还是真模型。
2. StubPredictor 是**占位规则，不是模型**，is_stub=True。策略层据此拒绝
   用它下真实订单（见主程序），避免占位实现被误当成模型上线。
3. 真实模型通过 ModelPredictor 接入，约定：
   - 用 joblib / pickle 落盘；
   - 对象需实现 predict_proba(X)；
   - 需带 classes_（或 classes）属性，值域覆盖 labels.CLASSES。
   加载失败必须显式报错，**绝不静默退回占位实现**——那等于偷偷换策略。

模型文件约定示例（训练侧）::

    import joblib
    joblib.dump({"model": clf, "feature_names": FEATURE_NAMES}, "runtime/models/usoil_15m.joblib")
"""
from __future__ import annotations

import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from features import FEATURE_NAMES, to_vector
from labels import CLASSES, DECLINE, RALLY, WASH, LabelSpec


@dataclass(frozen=True)
class Prediction:
    """一次预测结果。probs 三个类别概率之和为 1。"""

    label: str
    probs: dict[str, float]
    is_stub: bool
    note: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def prob(self, cls: str) -> float:
        return float(self.probs.get(cls, 0.0))


def _normalize_probs(raw: dict[str, float]) -> dict[str, float]:
    out = {c: max(0.0, float(raw.get(c, 0.0))) for c in CLASSES}
    total = sum(out.values())
    if total <= 0:
        return {c: 1.0 / len(CLASSES) for c in CLASSES}
    return {c: v / total for c, v in out.items()}


class StubPredictor:
    """占位预测器：透明规则，**不是模型**。

    只为打通「取数→特征→预测→决策」链路而存在，用于验证工程正确性。
    它的输出不构成任何交易依据；策略层禁止在非 dry_run 下使用它下单。
    """

    name = "stub"
    is_stub = True

    def __init__(self, spec: Optional[LabelSpec] = None) -> None:
        self.spec = spec or LabelSpec()

    def predict(self, feats: dict[str, float]) -> Prediction:
        eff_15 = float(feats["eff_15"])
        net_15 = float(feats["net_15"])
        rng_15 = float(feats["rng_15"])

        up = eff_15 if net_15 > 0 else 0.0
        down = eff_15 if net_15 < 0 else 0.0
        calm = max(0.0, 1.0 - rng_15 / (2.0 * self.spec.band)) if self.spec.band > 0 else 0.0

        probs = _normalize_probs({
            RALLY: 0.20 + 0.90 * up,
            DECLINE: 0.20 + 0.90 * down,
            WASH: 0.20 + 0.80 * calm,
        })
        label = max(CLASSES, key=lambda c: probs[c])
        return Prediction(
            label=label,
            probs=probs,
            is_stub=True,
            note="占位规则，非模型；仅用于验证链路",
            meta={"eff_15": eff_15, "net_15": net_15, "rng_15": rng_15},
        )


class ModelPredictor:
    """真实模型包装。

    支持两种落盘格式：
    - dict：{"model": <estimator>, "feature_names": [...]}（推荐，可校验特征顺序）
    - 直接是 estimator 对象
    """

    name = "model"
    is_stub = False

    def __init__(self, model: Any, feature_names: Optional[list[str]] = None,
                 source: str = "") -> None:
        classes = list(getattr(model, "classes_", None) or getattr(model, "classes", []) or [])
        if not classes:
            raise RuntimeError("模型缺少 classes_ / classes 属性，无法确定概率顺序")
        unknown = [c for c in classes if c not in CLASSES]
        if unknown:
            raise RuntimeError(f"模型类别含未定义标签: {unknown}，允许值 {CLASSES}")
        if feature_names is not None and list(feature_names) != list(FEATURE_NAMES):
            raise RuntimeError(
                "模型特征顺序与当前 FEATURE_NAMES 不一致：\n"
                f"  模型: {list(feature_names)}\n  当前: {list(FEATURE_NAMES)}\n"
                "必须用当前 features.py 重新训练，否则线上特征错位。"
            )
        self.model = model
        self.classes = classes
        self.source = source

    def predict(self, feats: dict[str, float]) -> Prediction:
        x = to_vector(feats)
        proba = self.model.predict_proba(x)
        row = proba[0] if hasattr(proba, "__len__") else proba
        raw = {cls: float(row[i]) for i, cls in enumerate(self.classes) if i < len(row)}
        probs = _normalize_probs(raw)
        label = max(CLASSES, key=lambda c: probs[c])
        return Prediction(
            label=label,
            probs=probs,
            is_stub=False,
            note=f"model:{self.source}",
            meta={"classes": self.classes},
        )


def _load_model_file(path: Path) -> tuple[Any, Optional[list[str]]]:
    try:
        import joblib  # noqa: F401
        import joblib as _joblib
        obj = _joblib.load(path)
    except Exception:
        with path.open("rb") as f:
            obj = pickle.load(f)

    if isinstance(obj, dict) and "model" in obj:
        names = obj.get("feature_names")
        return obj["model"], list(names) if names else None
    return obj, None


def load_predictor(cfg: dict, log=print):
    """按配置返回预测器。

    配置 predictor="model" 但加载失败时直接抛错：宁可策略不启动，
    也不能悄悄退回占位规则继续跑（那等于无声换策略）。
    """
    kind = str(cfg.get("predictor", "stub")).lower().strip()
    spec = LabelSpec.from_config(cfg)

    if kind != "model":
        log("[预测器] 使用占位规则（stub），不是模型；仅 dry_run 下允许运行")
        return StubPredictor(spec)

    model_path = str(cfg.get("model_path", "") or "").strip()
    if not model_path:
        raise RuntimeError("predictor=model 但未配置 model_path")
    path = Path(model_path)
    if not path.exists():
        raise RuntimeError(f"模型文件不存在: {path}")

    model, feature_names = _load_model_file(path)
    predictor = ModelPredictor(model, feature_names, source=str(path))
    log(f"[预测器] 已加载模型 {path} 类别={predictor.classes}")
    return predictor
