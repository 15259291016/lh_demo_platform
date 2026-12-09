#!/usr/bin/env python3
"""策略版本管理：save / list / show / diff / rollback。

一个版本 = 代码 + 静态配置 + 脱敏后的参数节 + 元数据 manifest。
瞬时状态（连胜倍率、评分流水、PID、当日风控 lock、持仓对、唐奇安 state）不进版本，
回退时原样保留——避免把真实交易历史抹掉。

用法：
  python tools/strategy_version.py list [策略]
  python tools/strategy_version.py save <策略> --note "说明"
  python tools/strategy_version.py show <策略> <版本|current>
  python tools/strategy_version.py diff <策略> <版本A> <版本B>
  python tools/strategy_version.py rollback <策略> <版本> [--dry-run] [--no-restart] [--yes]

<版本> 形如 v001；也可用 current 表示当前工作区状态。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VER_DIR = ROOT / "versions"
CFG_PATH = VER_DIR / "config.json"
REG_PATH = VER_DIR / "registry.json"

SENSITIVE_KEYS = {"login", "password", "passwd", "secret", "token", "api_key", "apikey", "path", "private_key"}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def dump_json(obj: Any, p: Path, trailing_newline: bool = True) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if trailing_newline:
        text += "\n"
    p.write_text(text, encoding="utf-8")


def atomic_write_bytes(data: bytes, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".sv_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def canonical(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def get_by_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.replace("/", ".").split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(f"配置路径不存在: {dotted} (卡在 {part})")
        cur = cur[part]
    return cur


def set_by_path(obj: dict, dotted: str, value: Any) -> None:
    parts = dotted.replace("/", ".").split(".")
    cur = obj
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
        if not isinstance(cur, dict):
            raise ValueError(f"配置路径冲突: {dotted}")
    cur[parts[-1]] = value


def merge_into(current: Any, incoming: Any) -> Any:
    """只补不删地合并：incoming 的键写入，current 独有的键原样保留。

    sensitive 快照经过 scrub，不含 login/password 等敏感键。回退若用整体
    覆盖会把这些键从真实配置里抹掉；改为逐键合并后，快照里没有的键保持
    现值不动，配置参数仍能按版本回退。
    """
    if isinstance(current, dict) and isinstance(incoming, dict):
        out = dict(current)
        for k, v in incoming.items():
            if k in out and isinstance(out[k], dict) and isinstance(v, dict):
                out[k] = merge_into(out[k], v)
            else:
                out[k] = v
        return out
    return incoming


def merge_by_path(obj: dict, dotted: str, value: Any) -> None:
    """按路径做只补不删合并，语义同 merge_into。"""
    parts = dotted.replace("/", ".").split(".")
    cur = obj
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
        if not isinstance(cur, dict):
            raise ValueError(f"配置路径冲突: {dotted}")
    leaf = parts[-1]
    cur[leaf] = merge_into(cur.get(leaf), value)


def scrub(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k.lower() not in SENSITIVE_KEYS}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


def git_head() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), stderr=subprocess.DEVNULL).decode().strip()
    except Exception:
        return "unknown"


def load_registry_file() -> dict:
    """平台注册的策略注册表（Web 注册页写入），不存在时返回空。"""
    path = ROOT / "runtime" / "strategy_registry.json"
    if not path.exists():
        return {"version": 1, "strategies": {}}
    try:
        data = load_json(path)
        return data if isinstance(data.get("strategies"), dict) else {"version": 1, "strategies": {}}
    except Exception:
        return {"version": 1, "strategies": {}}


def load_config() -> dict:
    """版本配置 = 内置策略(config.json) + 平台注册策略(strategy_registry.json)。

    平台注册的策略由用户在 Web 页手填脚本路径与版本文件清单，这里按其
    version 字段合并进来，与内置策略走完全相同的 save/diff/rollback 逻辑。
    """
    if not CFG_PATH.exists():
        print(f"[错误] 缺少版本配置 {CFG_PATH}", file=sys.stderr)
        sys.exit(2)
    cfg = load_json(CFG_PATH)
    reg = load_registry_file()
    for sid, entry in reg.get("strategies", {}).items():
        ver = entry.get("version") or {}
        if not ver.get("code"):
            continue
        cfg["strategies"][sid] = {
            "label": entry.get("name", sid),
            "code": ver.get("code", []),
            "sections": ver.get("sections", []),
            "sensitive": ver.get("sensitive", []),
            "whole": ver.get("whole", []),
            "registered": True,
        }
    return cfg


def load_registry() -> dict:
    if not REG_PATH.exists():
        return {"version": 1, "strategies": {}}
    return load_json(REG_PATH)


def strategy_names(cfg: dict) -> list[str]:
    return list(cfg["strategies"].keys())


def resolve_strategy(cfg: dict, name: str) -> dict:
    if name not in cfg["strategies"]:
        print(f"[错误] 未知策略 {name}。可选: {', '.join(strategy_names(cfg))}", file=sys.stderr)
        sys.exit(2)
    return cfg["strategies"][name]


# ---------- 快照捕获与物化 ----------

def capture(cfg: dict, name: str) -> tuple[list[dict], dict[str, bytes]]:
    """把策略当前状态捕获成 (文件清单, 快照内容bytes映射)。"""
    spec = resolve_strategy(cfg, name)
    files: list[dict] = []
    blobs: dict[str, bytes] = {}

    def add(kind: str, file: str, path: str, value: Any, snap_name: str) -> None:
        if kind in ("code", "whole"):
            data = (ROOT / file).read_bytes()
        else:
            data = canonical({"path": path, "value": value})
        files.append({"kind": kind, "file": file, "path": path, "snap": snap_name, "sha256": sha(data)})
        blobs[snap_name] = data

    idx = 0
    for file in spec.get("code", []):
        add("code", file, "", None, f"{idx:02d}_{Path(file).name}")
        idx += 1
    for item in spec.get("sections", []):
        value = get_by_path(load_json(ROOT / item["file"]), item["path"])
        add("section", item["file"], item["path"], value, f"{idx:02d}_{Path(item['file']).stem}.section.json")
        idx += 1
    for item in spec.get("sensitive", []):
        value = scrub(get_by_path(load_json(ROOT / item["file"]), item["path"]))
        add("sensitive", item["file"], item["path"], value, f"{idx:02d}_{Path(item['file']).stem}.sensitive.json")
        idx += 1
    for file in spec.get("whole", []):
        add("whole", file, "", None, f"{idx:02d}_{Path(file).name}")
        idx += 1
    return files, blobs


def shared_hashes(cfg: dict) -> dict[str, str]:
    out = {}
    for rel in cfg.get("shared_modules", []):
        p = ROOT / rel
        out[rel] = sha(p.read_bytes()) if p.exists() else "missing"
    return out


def version_dir(name: str, ver: str) -> Path:
    return VER_DIR / name / ver


def verify_manifest(manifest: dict, base: Path) -> bool:
    for f in manifest["files"]:
        p = base / "files" / f["snap"]
        if not p.exists() or sha(p.read_bytes()) != f["sha256"]:
            return False
    return True


# ---------- 命令 ----------

def cmd_list(cfg: dict, args) -> None:
    reg = load_registry()
    names = [args.strategy] if args.strategy else strategy_names(cfg)
    for name in names:
        spec = cfg["strategies"].get(name)
        if not spec:
            continue
        entry = reg["strategies"].get(name, {})
        vers = entry.get("versions", [])
        active = entry.get("active", "-")
        print(f"\n{name}  ({spec['label']})  最后保存={active}")
        if not vers:
            print("  (暂无版本，用 save 创建)")
            continue
        for v in vers:
            mpath = version_dir(name, v) / "manifest.json"
            note = load_json(mpath).get("note", "") if mpath.exists() else "?"
            mark = "*" if v == active else " "
            print(f" {mark} {v}  {note}")

        # active 只是"最后 save/rollback 的版本"，不等于"当前实际运行配置"。
        # 前端热改配置后 active 不会变，这里实时比对并显式提示，避免误读。
        if active in vers:
            try:
                _, cur_items = materialize(cfg, name, "current")
                _, act_items = materialize(cfg, name, active)
                cur = render_for_diff(cfg, name, cur_items)
                act = render_for_diff(cfg, name, act_items)
                drift = sorted(f for f in set(cur) | set(act) if cur.get(f) != act.get(f))
                if drift:
                    print(f"  当前配置: 与 {active} 不一致（热改动未纳入版本）: {', '.join(drift)}")
                    print(f"            建议 save 新版本，或 rollback {active} 回退")
                else:
                    print(f"  当前配置: 与 {active} 一致 ✓")
            except Exception as e:
                print(f"  当前配置: 无法比对（{e}）")
        else:
            print("  当前配置: 无有效 active 版本可比")


def cmd_save(cfg: dict, args) -> None:
    name = args.strategy
    resolve_strategy(cfg, name)
    note = args.note.strip() or "(无说明)"
    reg = load_registry()
    entry = reg["strategies"].setdefault(name, {"versions": [], "active": None})
    n = len(entry["versions"]) + 1
    while (version_dir(name, f"v{n:03d}")).exists():
        n += 1
    ver = f"v{n:03d}"
    base = version_dir(name, ver)
    files, blobs = capture(cfg, name)
    manifest = {
        "version": ver,
        "strategy": name,
        "label": cfg["strategies"][name]["label"],
        "created_at": now_str(),
        "note": note,
        "git_head": git_head(),
        "files": files,
        "shared_modules": shared_hashes(cfg),
    }
    dump_json(manifest, base / "manifest.json")
    for snap_name, data in blobs.items():
        atomic_write_bytes(data, base / "files" / snap_name)
    entry["versions"].append(ver)
    entry["active"] = ver
    dump_json(reg, REG_PATH)
    print(f"[保存] {name} {ver}  {note}")
    print(f"        共 {len(files)} 项：{sum(1 for f in files if f['kind']=='code')} 代码 / "
          f"{sum(1 for f in files if f['kind']=='section')} 配置节 / "
          f"{sum(1 for f in files if f['kind']=='sensitive')} 参数节 / "
          f"{sum(1 for f in files if f['kind']=='whole')} 独立配置")
    print(f"        目录: {base.relative_to(ROOT)}")


def resolve_version(cfg: dict, name: str, ver: str) -> Path:
    if ver == "current":
        return ROOT
    base = version_dir(name, ver)
    if not (base / "manifest.json").exists():
        print(f"[错误] {name} 版本 {ver} 不存在。用 list 查看可用版本。", file=sys.stderr)
        sys.exit(2)
    return base


def materialize(cfg: dict, name: str, ver: str) -> tuple[dict, list[dict]]:
    """返回 (目标状态 view, 文件清单)。view: file -> bytes 或 file -> {path: value}。"""
    if ver == "current":
        files, blobs = capture(cfg, name)
        manifest = {"files": files}
        view: dict[str, Any] = {}
        for f in files:
            data = blobs[f["snap"]]
            if f["kind"] in ("code", "whole"):
                view[f["file"]] = {"type": "raw", "data": data}
            else:
                parsed = json.loads(data)
                bucket = view.setdefault(f["file"], {"type": "sections", "items": []})
                bucket["items"].append((f["kind"], parsed["path"], parsed["value"]))
        return manifest, list(view.items())

    base = version_dir(name, ver)
    manifest = load_json(base / "manifest.json")
    if not verify_manifest(manifest, base):
        print(f"[错误] 版本 {ver} 快照校验失败（文件缺失或被篡改），已中止。", file=sys.stderr)
        sys.exit(2)
    view = {}
    for f in manifest["files"]:
        data = (base / "files" / f["snap"]).read_bytes()
        if f["kind"] in ("code", "whole"):
            view[f["file"]] = {"type": "raw", "data": data}
        else:
            parsed = json.loads(data)
            bucket = view.setdefault(f["file"], {"type": "sections", "items": []})
            bucket["items"].append((f["kind"], parsed["path"], parsed["value"]))
    return manifest, list(view.items())


def cmd_show(cfg: dict, args) -> None:
    name, ver = args.strategy, args.version
    if ver == "current":
        files, _ = capture(cfg, name)
        print(f"{name} current：{len(files)} 项")
        for f in files:
            print(f"  [{f['kind']:9}] {f['file']}" + (f"  @{f['path']}" if f["path"] else ""))
        return
    base = version_dir(name, ver)
    m = load_json(base / "manifest.json")
    print(f"版本 {ver}  {m['label']}")
    print(f"  说明      : {m['note']}")
    print(f"  创建时间  : {m['created_at']}")
    print(f"  git commit: {m['git_head']}")
    ok = verify_manifest(m, base)
    print(f"  完整性    : {'OK' if ok else '校验失败'}")
    print(f"  共享模块  :")
    for rel, h in m.get("shared_modules", {}).items():
        cur = shared_hashes(cfg).get(rel, "missing")
        flag = "" if cur == h else "  <-- 与当前不同（回退不改共享模块）"
        print(f"    {rel}: {h}{flag}")
    print("  快照清单  :")
    for f in m["files"]:
        print(f"    [{f['kind']:9}] {f['file']}" + (f"  @{f['path']}" if f["path"] else "") + f"  sha={f['sha256']}")


def render_for_diff(cfg: dict, name: str, view_items: list) -> dict[str, str]:
    out = {}
    for file, payload in view_items:
        if payload["type"] == "raw":
            out[file] = payload["data"].decode("utf-8", errors="replace")
        else:
            lines = []
            for kind, path, value in payload["items"]:
                lines.append(f"# {kind} @ {path}")
                lines.append(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
            out[file] = "\n".join(lines)
    return out


def cmd_diff(cfg: dict, args) -> None:
    name, va, vb = args.strategy, args.version_a, args.version_b
    _, items_a = materialize(cfg, name, va)
    _, items_b = materialize(cfg, name, vb)
    da = render_for_diff(cfg, name, items_a)
    db = render_for_diff(cfg, name, items_b)
    changed = 0
    for file in sorted(set(da) | set(db)):
        a = da.get(file, "").splitlines(keepends=True)
        b = db.get(file, "").splitlines(keepends=True)
        if a == b:
            continue
        changed += 1
        print(f"\n=== {file}  ({va} -> {vb}) ===")
        diff = difflib.unified_diff(a, b, fromfile=f"{va}:{file}", tofile=f"{vb}:{file}", n=2)
        sys.stdout.writelines(diff)
    if not changed:
        print(f"[差异] {va} 与 {vb} 内容一致（{len(da)} 项文件均相同）")


def api_call(cfg: dict, path: str, method: str = "GET", timeout: int = 30) -> str:
    url = cfg.get("api_base", "http://127.0.0.1:8000").rstrip("/") + path
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        raise RuntimeError(f"API 调用失败 {method} {url}: {e}")


def strategy_running(cfg: dict, name: str) -> bool:
    try:
        data = json.loads(api_call(cfg, "/api/exness/strategies/status"))
        s = data.get("strategies", {}).get(name, {})
        return bool(s.get("running"))
    except Exception:
        return False


def cmd_rollback(cfg: dict, args) -> None:
    name, ver = args.strategy, args.version
    manifest, items = materialize(cfg, name, ver)
    target = render_for_diff(cfg, name, items)
    _, cur_items = materialize(cfg, name, "current")
    current = render_for_diff(cfg, name, cur_items)

    changed = [f for f in sorted(set(current) | set(target)) if current.get(f) != target.get(f)]
    print(f"[回退预检] {name} -> {ver}  ({manifest.get('note', ver)})")
    print(f"  将改动 {len(changed)} 项：")
    for f in changed:
        print(f"    - {f}")
    if not changed:
        print("  当前状态已与目标版本一致，无需回退。")
        return

    if args.dry_run:
        print("\n[dry-run] 仅预演，未做任何改动。去掉 --dry-run 执行。\n")
        for f in changed:
            print(f"\n=== {f} ===")
            sys.stdout.writelines(difflib.unified_diff(
                current.get(f, "").splitlines(keepends=True),
                target.get(f, "").splitlines(keepends=True),
                fromfile="current", tofile=ver, n=2))
        return

    if not args.yes:
        print(f"\n⚠ 真下单环境：回退会停掉 {name} 策略并覆盖代码+配置。")
        ans = input("  确认回退？输入 yes 继续: ").strip().lower()
        if ans != "yes":
            print("  已取消。")
            return

    base_now = None
    try:
        # 1. 备份当前状态为一个新版本（不改 active）
        reg = load_registry()
        entry = reg["strategies"].setdefault(name, {"versions": [], "active": None})
        n = len(entry["versions"]) + 1
        while (version_dir(name, f"v{n:03d}")).exists():
            n += 1
        backup_ver = f"v{n:03d}"
        bbase = version_dir(name, backup_ver)
        bfiles, bblobs = capture(cfg, name)
        bmanifest = {
            "version": backup_ver, "strategy": name, "label": cfg["strategies"][name]["label"],
            "created_at": now_str(), "note": f"自动备份：回退 {ver} 之前",
            "git_head": git_head(), "files": bfiles, "shared_modules": shared_hashes(cfg),
        }
        dump_json(bmanifest, bbase / "manifest.json")
        for sn, data in bblobs.items():
            atomic_write_bytes(data, bbase / "files" / sn)
        entry["versions"].append(backup_ver)
        dump_json(reg, REG_PATH)
        base_now = bbase
        print(f"\n[1/5] 已把当前状态备份为 {backup_ver}（回错可再退回来）")

        # 2. 停策略
        if not args.no_restart:
            api_call(cfg, f"/api/exness/strategies/{name}/stop", "POST")
            print(f"[2/5] 已停策略 {name}")
        else:
            print("[2/5] --no-restart：跳过停策略")

        # 3. 覆盖文件
        for file, payload in items:
            p = ROOT / file
            if payload["type"] == "raw":
                atomic_write_bytes(payload["data"], p)
            else:
                had_newline = p.exists() and p.read_bytes().endswith(b"\n")
                doc = load_json(p) if p.exists() else {}
                for kind, path, value in payload["items"]:
                    if kind == "sensitive":
                        # 脱敏快照不含敏感键，只补不删：快照里没有的键（密码等）保留现值
                        merge_by_path(doc, path, value)
                    else:
                        set_by_path(doc, path, value)
                dump_json(doc, p, trailing_newline=had_newline)
        print(f"[3/5] 已覆盖 {len(items)} 项（代码+配置整体写入，瞬时状态未动）")

        # 4. 语法检查
        for file in cfg["strategies"][name].get("code", []):
            py_compile.compile(str(ROOT / file), doraise=True)
        print("[4/5] 语法检查通过")

        # 5. 重启 + 核对
        if not args.no_restart:
            api_call(cfg, f"/api/exness/strategies/{name}/start", "POST", timeout=40)
            import time
            time.sleep(8)
            status = json.loads(api_call(cfg, "/api/exness/strategies/status"))
            s = status.get("strategies", {}).get(name, {})
            ok = s.get("running") and not s.get("stale") and not s.get("identity_unknown")
            print(f"[5/5] 已重启：running={s.get('running')} pid={s.get('pid')} stale={s.get('stale')} "
                  f"identity_unknown={s.get('identity_unknown')} -> {'正常' if ok else '需人工核对'}")
        else:
            print("[5/5] --no-restart：跳过重启，请自行启动策略")

        entry["active"] = ver
        dump_json(reg, REG_PATH)
        print(f"\n[完成] {name} 已回退到 {ver}。备份在 {backup_ver}。")

    except Exception as e:
        print(f"\n[失败] {e}", file=sys.stderr)
        if base_now:
            print(f"  当前状态已备份为 {base_now.name}，可用 rollback 退回；文件可能处于部分覆盖状态，请人工核对。", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="策略版本管理 save/list/show/diff/rollback")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出版本")
    p_list.add_argument("strategy", nargs="?")

    p_save = sub.add_parser("save", help="保存当前状态为新版本")
    p_save.add_argument("strategy")
    p_save.add_argument("--note", default="", help="版本说明")

    p_show = sub.add_parser("show", help="查看版本详情")
    p_show.add_argument("strategy")
    p_show.add_argument("version")

    p_diff = sub.add_parser("diff", help="对比两个版本")
    p_diff.add_argument("strategy")
    p_diff.add_argument("version_a")
    p_diff.add_argument("version_b")

    p_rb = sub.add_parser("rollback", help="回退到指定版本")
    p_rb.add_argument("strategy")
    p_rb.add_argument("version")
    p_rb.add_argument("--dry-run", action="store_true", help="仅预演不改动")
    p_rb.add_argument("--no-restart", action="store_true", help="只回退文件，不动策略进程")
    p_rb.add_argument("--yes", action="store_true", help="跳过二次确认")

    args = parser.parse_args()
    cfg = load_config()
    {
        "list": cmd_list, "save": cmd_save, "show": cmd_show,
        "diff": cmd_diff, "rollback": cmd_rollback,
    }[args.cmd](cfg, args)


if __name__ == "__main__":
    main()
