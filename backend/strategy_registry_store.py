"""平台策略注册表的持久化与安全校验。

用户在平台上填写策略脚本路径 + 版本管理文件清单，本模块负责：
  1. 白名单校验（路径必须在项目内、策略入口必须在 strategies/ 下）
  2. 唯一性校验（策略 ID、magic 号）
  3. 原子读写 runtime/strategy_registry.json

安全约定：HTTP 客户端只能提交"路径字符串 + 声明"，不能提交代码内容；
所有路径都经 resolve() 后校验归属，杜绝 ../ 穿越到项目外执行任意脚本。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

REGISTRY_NAME = "strategy_registry.json"
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# 内置策略 id 与 magic：从项目权威定义推导，避免硬编码漂移。
# 这五个策略原本就在 registries.py（启停）+ versions/config.json（版本基线）里，
# 平台"注册"它们只是为了纳入 Web 统一管理，不能让注销把它从启停/版本里删掉。
def _builtin_ids_and_magic(root: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    # 启停注册表里的内置 id（权威来源，覆盖新增内置策略）
    try:
        from strategy_management.registries import build_exness_registry, build_binance_registry
        for build in (build_exness_registry, build_binance_registry):
            for spec in _iter_specs(build(root)):
                out[spec.strategy_id] = 0
    except Exception:
        pass
    # magic 从 identity 映射取（与持仓归属同一数据源）；只保留 id 命中的
    try:
        from strategy_identity import magic_map
        by_owner = {owner: magic for magic, owner in magic_map(str(root)).items()}
        for sid in list(out):
            if sid in by_owner:
                out[sid] = int(by_owner[sid])
    except Exception:
        pass
    return out


def _iter_specs(registry: Any) -> list[Any]:
    """兼容 StrategyRegistry.catalog() 返回 id 列表。"""
    try:
        return [type("S", (), {"strategy_id": c["strategy_id"]})()
                for c in registry.catalog()]
    except Exception:
        return []


def is_builtin(root: str | Path, strategy_id: str, magic: int = 0) -> bool:
    """该 id 是否为内置策略（按 id 判定，magic 仅作辅助日志）。

    内置策略可以纳入平台注册表统一管理，但注销时不能删启停条目、不能归档
    版本基线——它们由内置注册表与 versions/config.json 维护。
    """
    return str(strategy_id).strip() in _builtin_ids_and_magic(Path(root).resolve())

# 与 tools/strategy_version.py 的脱敏键保持一致：whole 是整文件原样快照，
# 一旦含这些键就会把凭据写进 versions/ 快照目录（而 versions/ 进 git）。
SENSITIVE_KEYS = {
    "login", "password", "passwd", "secret", "token",
    "api_key", "apikey", "private_key",
}


def _has_sensitive_keys(obj: Any) -> bool:
    if isinstance(obj, dict):
        return any(
            str(k).lower() in SENSITIVE_KEYS or _has_sensitive_keys(v)
            for k, v in obj.items()
        )
    if isinstance(obj, list):
        return any(_has_sensitive_keys(v) for v in obj)
    return False


def _path_exists(obj: Any, dotted: str) -> bool:
    """校验配置节路径在 json 里真实存在（与版本工具的 get_by_path 同口径）。"""
    cur = obj
    for part in dotted.replace("/", ".").split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def registry_path(root: str | Path) -> Path:
    return Path(root).resolve() / "runtime" / REGISTRY_NAME


def load_registry(root: str | Path) -> dict[str, Any]:
    path = registry_path(root)
    if not path.exists():
        return {"version": 1, "strategies": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        # 注册表损坏时返回空而不崩溃；下次注册会覆盖修复
        return {"version": 1, "strategies": {}}
    if not isinstance(data, dict) or not isinstance(data.get("strategies"), dict):
        return {"version": 1, "strategies": {}}
    return data


def save_registry(root: str | Path, data: dict[str, Any]) -> None:
    path = registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".reg_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _safe_rel_path(root: Path, rel: str, label: str, *, must_exist: bool = True) -> Path:
    """把用户填的相对路径解析为项目内的绝对路径，拒绝越界。"""
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError(f"{label} 不能为空")
    rel = rel.strip().replace("\\", "/")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise ValueError(f"{label} 必须是项目内相对路径: {rel}")
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"{label} 越出项目目录: {rel}")
    if ".." in Path(rel).parts:
        raise ValueError(f"{label} 不允许包含 ..: {rel}")
    if must_exist and not target.exists():
        raise ValueError(f"{label} 文件不存在: {rel}")
    return target


class RegistrationError(ValueError):
    """注册校验失败，带可直接展示给用户的中文原因。"""


# ── 平台注册策略的交易参数（用户故事：注册即填齐，填齐才能运行） ──────
# 内置策略的参数在各自 runtime/*.json 里已维护，不通过注册表重复填写；
# 平台新注册的策略必须在这三组都填好，否则策略会「裸跑」（无单笔/单日止损、
# 手数兜底 0.01）。validate_trading_params 在注册/编辑时强制校验。
PARAM_GROUPS = ("trade_sl_tp", "daily_risk", "lot")


def _num(value: Any, field: str, *, minimum: float = 0.0) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise RegistrationError(f"{field} 必须是数字")
    if n < minimum:
        raise RegistrationError(f"{field} 不能小于 {minimum}")
    return n


def validate_trading_params(params: Any, *, builtin: bool = False) -> dict[str, Any]:
    """校验并规范化注册策略的三组交易参数。

    trade_sl_tp: enabled/mode(usd|price)/stop/target/server_sl_tp
    daily_risk : enabled/mode(usd|principal_pct)/target/stop/section
    lot        : mode(fixed)/fixed_lot  —— 注册策略统一只支持固定手数，
                 避免自动手数依赖策略内部实现（新策略未必实现连胜倍率）。
    """
    if builtin:
        # 内置策略沿用既有配置，params 可缺省；传了也只做最小校验。
        return dict(params) if isinstance(params, dict) else {}
    if not isinstance(params, dict):
        raise RegistrationError("请填写交易参数（单笔止盈止损 / 单日风控 / 手数）")
    missing = [g for g in PARAM_GROUPS if g not in params]
    if missing:
        raise RegistrationError("缺少交易参数分组：" + "、".join(missing))

    out: dict[str, Any] = {}

    t = params["trade_sl_tp"]
    if not isinstance(t, dict):
        raise RegistrationError("单笔止盈止损参数格式错误")
    mode = str(t.get("mode", "usd")).strip().lower()
    if mode not in ("usd", "price"):
        raise RegistrationError("单笔止盈止损模式只能是 usd 或 price")
    out["trade_sl_tp"] = {
        "enabled": bool(t.get("enabled", True)),
        "mode": mode,
        "stop": _num(t.get("stop"), "单笔止损 stop"),
        "target": _num(t.get("target"), "单笔止盈 target"),
        "server_sl_tp": bool(t.get("server_sl_tp", False)),
    }

    d = params["daily_risk"]
    if not isinstance(d, dict):
        raise RegistrationError("单日风控参数格式错误")
    mode = str(d.get("mode", "usd")).strip().lower()
    if mode not in ("usd", "principal_pct"):
        raise RegistrationError("单日风控模式只能是 usd 或 principal_pct")
    out["daily_risk"] = {
        "enabled": bool(d.get("enabled", True)),
        "mode": mode,
        "target": _num(d.get("target"), "单日目标 target"),
        "stop": _num(d.get("stop"), "单日止损 stop"),
        "section": str(d.get("section", "")).strip(),
    }

    l = params["lot"]
    if not isinstance(l, dict):
        raise RegistrationError("手数参数格式错误")
    lot_mode = str(l.get("mode", "fixed")).strip().lower()
    if lot_mode != "fixed":
        raise RegistrationError("新注册策略暂只支持固定手数（mode=fixed）")
    fixed_lot = round(_num(l.get("fixed_lot"), "固定手数 fixed_lot", minimum=0.01), 2)
    if fixed_lot > 100:
        raise RegistrationError("固定手数不能超过 100 手")
    out["lot"] = {"mode": "fixed", "fixed_lot": fixed_lot}

    return out


def params_complete(root: str | Path, strategy_id: str) -> tuple[bool, str]:
    """启动守卫用：注册策略是否已填齐参数且写入三个共享模块。

    返回 (是否完整, 缺什么)。内置策略/未注册策略直接视为通过（它们由
    内置配置保证不裸跑）。
    """
    root = Path(root).resolve()
    reg = load_registry(root)
    entry = reg["strategies"].get(strategy_id)
    if entry is None or entry.get("builtin"):
        return True, ""
    params = entry.get("params")
    if not isinstance(params, dict) or any(g not in params for g in PARAM_GROUPS):
        return False, "尚未填写完整的交易参数（单笔止盈止损 / 单日风控 / 手数）"
    try:
        validate_trading_params(params)
    except RegistrationError as e:
        return False, str(e)
    # 参数确已落盘到三个共享模块（防止注册表写了但同步失败）
    try:
        import daily_risk
        import lot_size
        import trade_sl_tp
        if strategy_id not in trade_sl_tp.load_config(force=True).get("strategies", {}):
            return False, "单笔止盈止损配置未写入共享模块"
        if strategy_id not in daily_risk.load_config(force=True).get("strategies", {}):
            return False, "单日风控配置未写入共享模块"
        if strategy_id not in lot_size.load_config(force=True).get("strategies", {}):
            return False, "手数配置未写入共享模块"
    except Exception as e:
        return False, f"无法核对共享模块配置: {e}"
    return True, ""


def apply_params(root: str | Path, strategy_id: str, name: str, params: dict[str, Any]) -> None:
    """把注册策略的三组参数写进共享模块 + 创建连胜倍率状态文件。

    三个共享模块都是「合并保存」，只动该策略那一条，不影响内置策略。
    写入顺序：先参数后状态文件；任何一步失败由调用方回滚注册。
    """
    import daily_risk
    import lot_size
    import trade_sl_tp

    root = Path(root).resolve()
    t = params["trade_sl_tp"]
    trade_sl_tp.save_config({strategy_id: {
        "label": name,
        "enabled": t["enabled"],
        "mode": t["mode"],
        "stop": t["stop"],
        "target": t["target"],
        "server_sl_tp": t["server_sl_tp"],
    }})
    d = params["daily_risk"]
    daily_risk.save_config({strategy_id: {
        "label": name,
        "section": d["section"],
        "enabled": d["enabled"],
        "mode": d["mode"],
        "target": d["target"],
        "stop": d["stop"],
    }})
    l = params["lot"]
    lot_size.save_config({strategy_id: {
        "label": name,
        "mode": "fixed",
        "fixed_lot": l["fixed_lot"],
        "supports_auto": False,
    }})

    # 连胜倍率状态文件：新建策略只写初始值，已存在则保留（不覆盖历史）
    mom = root / "runtime" / f"{strategy_id}_momentum.json"
    mom.parent.mkdir(parents=True, exist_ok=True)
    if not mom.exists():
        from datetime import datetime
        mom.write_text(json.dumps({
            "current_mult": 1.0, "win_streak": 0, "loss_streak": 0,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def purge_params(root: str | Path, strategy_id: str) -> list[str]:
    """注销时物理删除该策略在三个共享模块里的条目 + 连胜倍率状态文件。

    共享模块没有「删除条目」API，这里读全量、pop 该键、原子写回。
    返回已删除的项目清单，供前端给用户明确反馈。
    """
    root = Path(root).resolve()
    removed: list[str] = []

    def _drop(path: Path, label: str) -> None:
        if not path.exists():
            return
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
            strategies = data.get("strategies") if isinstance(data, dict) else None
            if not isinstance(strategies, dict) or strategy_id not in strategies:
                return
            strategies.pop(strategy_id)
            data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            removed.append(label)
        except Exception:
            pass  # 清理失败不阻断注销

    from datetime import datetime
    _drop(root / "runtime" / "trade_sl_tp.json", "单笔止盈止损")
    _drop(root / "runtime" / "daily_risk.json", "单日风控")
    _drop(root / "runtime" / "lot_size.json", "手数")

    mom = root / "runtime" / f"{strategy_id}_momentum.json"
    if mom.exists():
        try:
            mom.unlink()
            removed.append("连胜倍率状态")
        except OSError:
            pass
    return removed


def validate_registration(root: str | Path, entry: dict[str, Any], *, exclude_id: str | None = None) -> dict[str, Any]:
    """校验平台提交的注册信息，返回规范化后的条目。"""
    root = Path(root).resolve()
    if not isinstance(entry, dict):
        raise RegistrationError("注册信息格式错误")

    strategy_id = str(entry.get("id", "")).strip()
    if not ID_PATTERN.fullmatch(strategy_id):
        raise RegistrationError("策略 ID 只能用小写字母/数字/下划线，且以字母开头，最长 64 字符")

    name = str(entry.get("name", "")).strip()
    if not name:
        raise RegistrationError("策略显示名称不能为空")

    platform = str(entry.get("platform", "exness")).strip()
    if platform not in ("exness", "binance"):
        raise RegistrationError("平台只能是 exness 或 binance")

    # 脚本入口：必须在 strategies/ 下，且是 .py 文件
    script_rel = str(entry.get("script", "")).strip()
    if not script_rel:
        raise RegistrationError("请填写策略文件位置")
    script = _safe_rel_path(root, script_rel, "策略文件")
    strategies_root = (root / "strategies").resolve()
    if not script.is_relative_to(strategies_root):
        raise RegistrationError("策略文件必须位于项目 strategies/ 目录内")
    if script.suffix.lower() != ".py":
        raise RegistrationError("策略文件必须是 .py 文件")
    if not script.is_file():
        raise RegistrationError(f"策略文件不存在: {script_rel}")

    # 工作目录：默认取脚本所在目录，也可手填，但必须在 strategies/ 下
    cwd_rel = str(entry.get("cwd", "")).strip() or str(script.parent.relative_to(root))
    cwd = _safe_rel_path(root, cwd_rel, "工作目录", must_exist=False)
    if not cwd.is_relative_to(strategies_root):
        raise RegistrationError("工作目录必须位于项目 strategies/ 目录内")
    if not cwd.is_dir():
        raise RegistrationError(f"工作目录不存在: {cwd_rel}")

    # magic：用于成交归属，必须正整数且全局唯一
    try:
        magic = int(entry.get("magic", 0))
    except (TypeError, ValueError):
        raise RegistrationError("magic 必须是整数")
    if not (1 <= magic <= 2**31 - 1):
        raise RegistrationError("magic 必须是 1 ~ 2147483647 的整数")

    # 版本管理文件清单：code / sections / sensitive / whole，全部手动填写
    ver = entry.get("version")
    if not isinstance(ver, dict):
        raise RegistrationError("缺少版本管理文件清单")
    code = _validate_path_list(root, ver.get("code", []), "代码文件", must_exist=True, suffix=".py")
    whole = _validate_path_list(
        root, ver.get("whole", []), "独立配置文件", must_exist=True,
        suffix=".json", forbid_sensitive=True,
    )
    sections = _validate_sections(root, ver.get("sections", []), "配置节")
    sensitive = _validate_sections(root, ver.get("sensitive", []), "脱敏参数节")

    if not code:
        raise RegistrationError("版本清单至少要有 1 个代码文件")
    if script_rel.replace("\\", "/") not in code:
        code.append(script_rel.replace("\\", "/"))

    # 唯一性：ID 和 magic 都不能与现有策略冲突
    reg = load_registry(root)
    for sid, existing in reg["strategies"].items():
        if sid == exclude_id:
            continue
        if sid == strategy_id:
            raise RegistrationError(f"策略 ID 已存在: {strategy_id}")
        if int(existing.get("magic", 0)) == magic:
            raise RegistrationError(f"magic {magic} 已被 {sid} 占用")

    # 内置策略的 magic 分散在 setting.json / 独立配置里，也要查，否则持仓归属会错乱
    try:
        from strategy_identity import magic_map
        for used_magic, owner in magic_map(str(root)).items():
            if used_magic == magic and owner != strategy_id:
                raise RegistrationError(f"magic {magic} 已被内置策略 {owner} 占用")
    except ImportError:
        pass

    # 内置策略同名注册时打标记，供注销/同步走"只摘注册、不动内置"的保守路径
    builtin = is_builtin(root, strategy_id, magic)

    # 交易参数：内置策略豁免（已有独立配置），平台新注册必须填齐三组
    params = validate_trading_params(entry.get("params"), builtin=builtin)

    return {
        "id": strategy_id,
        "name": name,
        "platform": platform,
        "description": str(entry.get("description", "")).strip() or f"平台注册策略 {name}",
        "script": script_rel.replace("\\", "/"),
        "cwd": cwd_rel.replace("\\", "/"),
        "magic": magic,
        "enabled": bool(entry.get("enabled", True)),
        "builtin": builtin,
        "params": params,
        "version": {
            "code": code,
            "sections": sections,
            "sensitive": sensitive,
            "whole": whole,
        },
        "registered_at": str(entry.get("registered_at", "")),
    }


def _validate_path_list(
    root: Path, items: Any, label: str, *, must_exist: bool,
    suffix: str | None = None, forbid_sensitive: bool = False,
) -> list[str]:
    """校验路径字符串列表。

    forbid_sensitive=True（whole 整文件快照）时额外拒绝含账号密码的 json，
    避免凭据随版本快照进入 versions/ 并被 git 提交。
    """
    if not isinstance(items, list):
        raise RegistrationError(f"{label} 必须是列表")
    out: list[str] = []
    for raw in items:
        # 拒绝 {file, path} 对象等误填：早期版本 str(raw) 会拼成乱码路径，
        # 报错信息误导用户以为是文件不存在。
        if not isinstance(raw, str):
            raise RegistrationError(
                f"{label} 必须填写路径字符串（不能是带字段的对象），收到: {raw!r}"
            )
        rel = raw.strip().replace("\\", "/")
        if not rel:
            continue
        p = _safe_rel_path(root, rel, label, must_exist=must_exist)
        if suffix and p.suffix.lower() != suffix:
            raise RegistrationError(f"{label} 必须是 {suffix} 文件: {rel}")
        if forbid_sensitive:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception as e:
                raise RegistrationError(f"{label} 无法解析 json（无法确认是否含凭据）: {rel} - {e}")
            if _has_sensitive_keys(data):
                raise RegistrationError(
                    f"{label} {rel} 含账号/密码等凭据字段，禁止整文件纳入版本快照；"
                    f"请改用「脱敏参数节」类型（会自动擦除凭据）"
                )
        if rel not in out:
            out.append(rel)
    return out


def _validate_sections(root: Path, items: Any, label: str = "配置节") -> list[dict[str, str]]:
    if not isinstance(items, list):
        raise RegistrationError(f"{label}清单必须是列表")
    out: list[dict[str, str]] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise RegistrationError(f"{label}必须是 {{file, path}} 对象")
        rel = str(raw.get("file", "")).strip().replace("\\", "/")
        path = str(raw.get("path", "")).strip()
        if not rel or not path:
            raise RegistrationError(f"{label}必须同时填写文件与节路径")
        p = _safe_rel_path(root, rel, f"{label}文件")
        if p.suffix.lower() != ".json":
            raise RegistrationError(f"{label}文件必须是 json: {rel}")
        # 节不存在时注册会"校验通过"，但保存版本时版本工具的 get_by_path
        # 会抛 KeyError 崩溃。在这里提前拦住，并给出可操作的报错。
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            raise RegistrationError(f"{label}文件无法解析 json: {rel} - {e}")
        if not _path_exists(data, path):
            raise RegistrationError(
                f"{label}不存在: {rel} 中没有「{path}」这一节。"
                f"请先在该文件里创建该节，或改填已存在的节路径"
            )
        out.append({"file": rel, "path": path})
    return out


def add_strategy(root: str | Path, entry: dict[str, Any]) -> dict[str, Any]:
    from datetime import datetime

    normalized = validate_registration(root, entry)
    normalized["registered_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    reg = load_registry(root)
    reg["strategies"][normalized["id"]] = normalized
    save_registry(root, reg)
    # 参数落地：写三个共享模块并建连胜倍率状态文件。失败则回滚注册表，
    # 避免出现「注册成功但参数没写进去」的裸跑策略。
    try:
        if not normalized.get("builtin") and normalized.get("params"):
            apply_params(root, normalized["id"], normalized["name"], normalized["params"])
    except Exception:
        reg2 = load_registry(root)
        reg2["strategies"].pop(normalized["id"], None)
        save_registry(root, reg2)
        purge_params(root, normalized["id"])
        raise
    return normalized


def update_strategy(root: str | Path, strategy_id: str, entry: dict[str, Any]) -> dict[str, Any]:
    reg = load_registry(root)
    if strategy_id not in reg["strategies"]:
        raise RegistrationError(f"策略不存在: {strategy_id}")
    old = reg["strategies"][strategy_id]
    payload = dict(entry)
    payload["id"] = strategy_id
    payload["registered_at"] = old.get("registered_at", "")
    normalized = validate_registration(root, payload, exclude_id=strategy_id)
    normalized["registered_at"] = old.get("registered_at", "")
    reg["strategies"][strategy_id] = normalized
    save_registry(root, reg)
    try:
        if not normalized.get("builtin") and normalized.get("params"):
            apply_params(root, strategy_id, normalized["name"], normalized["params"])
    except Exception:
        # 注册表已更新到新值，但共享模块没同步成功：恢复旧条目
        reg2 = load_registry(root)
        reg2["strategies"][strategy_id] = old
        save_registry(root, reg2)
        raise
    return normalized


def remove_strategy(root: str | Path, strategy_id: str) -> dict[str, Any]:
    reg = load_registry(root)
    if strategy_id not in reg["strategies"]:
        raise RegistrationError(f"策略不存在: {strategy_id}")
    entry = reg["strategies"].pop(strategy_id)
    save_registry(root, reg)
    return entry


def published_magic_map(root: str | Path) -> dict[int, str]:
    """返回注册策略的 magic -> id 映射，供 strategy_identity 合并。"""
    reg = load_registry(root)
    return {
        int(v["magic"]): sid
        for sid, v in reg["strategies"].items()
        if v.get("magic") and int(v["magic"]) > 0
    }
