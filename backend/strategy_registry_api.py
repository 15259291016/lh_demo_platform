"""平台策略注册与版本管理 API 的实现函数。

由 main.py 挂载路由。版本操作复用 tools/strategy_version.py（已验证的
save/diff/rollback 逻辑），避免两套实现漂移。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from strategy_management.models import StrategySpec
from strategy_registry_store import (
    RegistrationError,
    add_strategy,
    load_registry,
    params_complete,
    published_magic_map,
    purge_params,
    remove_strategy,
    update_strategy,
    validate_registration,
)

PY = sys.executable


def _tool(root: str | Path, *args: str, timeout: int = 120) -> str:
    script = Path(root) / "tools" / "strategy_version.py"
    proc = subprocess.run(
        [PY, str(script), *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise RuntimeError(out.strip() or f"版本命令失败(exit={proc.returncode})")
    return out


def list_registered(root: str | Path) -> dict[str, Any]:
    reg = load_registry(root)
    items = []
    for sid, entry in reg["strategies"].items():
        items.append({
            "id": sid,
            "name": entry.get("name", sid),
            "platform": entry.get("platform", "exness"),
            "script": entry.get("script"),
            "cwd": entry.get("cwd"),
            "magic": entry.get("magic"),
            "enabled": entry.get("enabled", True),
            "description": entry.get("description", ""),
            "registered_at": entry.get("registered_at", ""),
            "builtin": bool(entry.get("builtin")),
            "params": entry.get("params", {}),
            "params_complete": params_complete(root, sid)[0],
            "version": entry.get("version", {}),
        })
    return {"ok": True, "strategies": items}


def register(root: str | Path, payload: dict[str, Any]) -> dict[str, Any]:
    entry = add_strategy(root, payload)
    extra = "" if entry.get("builtin") else "；交易参数已写入单笔/单日/手数模块，可在各面板调整"
    return {"ok": True, "strategy": entry,
            "message": f"已注册策略 {entry['id']}，可在「策略」页启停{extra}"}


def preview_registration(root: str | Path, payload: dict[str, Any]) -> dict[str, Any]:
    """只校验不写入，用于注册表单的即时反馈。"""
    entry = validate_registration(root, payload)
    return {"ok": True, "entry": entry}


def modify(root: str | Path, strategy_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    entry = update_strategy(root, strategy_id, payload)
    return {"ok": True, "strategy": entry}


def unregister(root: str | Path, strategy_id: str) -> dict[str, Any]:
    entry = remove_strategy(root, strategy_id)
    note = ""
    cleanup = ""
    if entry.get("builtin"):
        # 内置策略只是从平台注册表里"摘下来"，启停定义与 v001 基线仍由
        # registries.py / versions 维护，绝不能归档/删除。
        note = "内置策略：仅移除平台注册，启停/版本基线/交易参数均保留"
    else:
        note = _archive_versions(root, strategy_id)
        # 用户故事：注销时把注册时新增的模块条目一并删除
        removed = purge_params(root, strategy_id)
        cleanup = ("；已清理：" + "、".join(removed)) if removed else ""
    return {
        "ok": True,
        "message": f"已注销策略 {strategy_id}（脚本文件保留）{cleanup}",
        "version_archive": note,
        "params_cleaned": cleanup,
    }


def _archive_versions(root: str | Path, strategy_id: str) -> str:
    """注销后清理版本索引并把快照目录归档（不删除，保证可恢复）。

    versions/registry.json 里的条目必须清掉：否则同名策略再注册时会读到
    旧版本索引，误以为已有 v001。快照目录不直接删除，改移到 .archive/，
    避免误注销造成不可逆损失。
    """
    root = Path(root).resolve()
    ver_dir = root / "versions"
    reg_path = ver_dir / "registry.json"
    cleaned = False
    if reg_path.exists():
        try:
            raw = reg_path.read_text(encoding="utf-8")
            trailing = raw.endswith("\n")
            reg = json.loads(raw)
            if strategy_id in reg.get("strategies", {}):
                reg["strategies"].pop(strategy_id, None)
                reg_path.write_text(
                    json.dumps(reg, ensure_ascii=False, indent=2) + ("\n" if trailing else ""),
                    encoding="utf-8",
                )
                cleaned = True
        except Exception:
            pass  # 索引清理失败不阻断注销（快照归档仍会执行）

    snap_dir = ver_dir / strategy_id
    archived = ""
    if snap_dir.is_dir():
        try:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            archive_root = ver_dir / ".archive"
            archive_root.mkdir(parents=True, exist_ok=True)
            dest = archive_root / f"{strategy_id}_{stamp}"
            shutil.move(str(snap_dir), str(dest))
            archived = f"versions/.archive/{dest.name}"
        except Exception:
            archived = f"归档失败，快照仍在 versions/{strategy_id}/（请手动处理）"
    return (("版本索引已清理" if cleaned else "版本索引无记录") +
            ("；" + archived if archived else ""))


def registered_specs(root: str | Path, platform: str = "exness") -> list[StrategySpec]:
    """把平台注册的策略转成 StrategySpec，供 process manager 启停。"""
    root = Path(root).resolve()
    reg = load_registry(root)
    specs: list[StrategySpec] = []
    for sid, entry in reg["strategies"].items():
        if entry.get("platform") != platform or not entry.get("enabled", True):
            continue
        script = root / str(entry["script"])
        cwd = root / str(entry["cwd"])
        if not script.is_file() or not cwd.is_dir():
            continue
        specs.append(StrategySpec(
            sid, platform, entry.get("name", sid),
            entry.get("description", f"平台注册策略 {sid}"),
            "mt5" if platform == "exness" else "python",
            script, cwd, None,
        ))
    return specs


def versions_list(root: str | Path, strategy_id: str) -> dict[str, Any]:
    out = _tool(root, "list", strategy_id)
    # 同时给出当前配置是否与 active 一致（list 已打印这一行）
    return {"ok": True, "output": out}


def versions_save(root: str | Path, strategy_id: str, note: str) -> dict[str, Any]:
    out = _tool(root, "save", strategy_id, "--note", note or "(无说明)")
    return {"ok": True, "output": out}


def versions_show(root: str | Path, strategy_id: str, version: str) -> dict[str, Any]:
    out = _tool(root, "show", strategy_id, version)
    return {"ok": True, "output": out}


def versions_diff(root: str | Path, strategy_id: str, a: str, b: str) -> dict[str, Any]:
    out = _tool(root, "diff", strategy_id, a, b)
    return {"ok": True, "output": out}


def versions_rollback(
    root: str | Path, strategy_id: str, version: str, *, dry_run: bool = False
) -> dict[str, Any]:
    args = ["rollback", strategy_id, version, "--yes"]
    if dry_run:
        args.append("--dry-run")
    out = _tool(root, *args, timeout=180)
    return {"ok": True, "output": out, "dry_run": dry_run}


def sync_managers(root: str | Path, managers: dict[str, Any]) -> None:
    """把注册策略注入各平台 process manager 的 _defs，使注册后立即能启停。

    只增改注册策略自己的条目（带 ``_registered`` 标记），不动内置策略；
    注销/禁用/脚本失效时删除对应条目。
    """
    reg = load_registry(root)
    for platform, mgr in managers.items():
        if mgr is None:
            continue
        desired: dict[str, dict[str, Any]] = {}
        for sid, entry in reg["strategies"].items():
            if entry.get("platform") != platform or not entry.get("enabled", True):
                continue
            script = Path(root) / str(entry["script"])
            cwd = Path(root) / str(entry["cwd"])
            if not script.is_file() or not cwd.is_dir():
                continue
            # 内置策略同名注册：不打 _registered 标记，注销时就不会从内置启停里删掉它
            desired[sid] = {
                "script": script, "cwd": cwd,
                "_registered": not bool(entry.get("builtin")),
            }
        # 清掉已注销/已禁用/已失效的注册策略（只删带标记的，内置策略不动）
        for sid, spec in list(mgr._defs.items()):
            if spec.get("_registered") and sid not in desired:
                mgr._defs.pop(sid, None)
        mgr._defs.update(desired)

