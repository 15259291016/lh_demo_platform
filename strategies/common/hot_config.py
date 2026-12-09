"""策略配置热读取辅助。

用途：把原来「启动时读一次」的 setting.json 策略节，改成每轮巡检检查文件签名，
有变化就重新加载并替换内存中的 cfg 对象。登录凭据 / MT5 终端路径仍只在启动时使用，
热读取只更新交易参数，避免运行中悄悄换账户。

用法（策略 main 中）：
    reloader = StrategyConfigReloader("黄金快攻", setting_path, load_config, extra_paths=[...])
    run_loop(cfg, reloader)
循环开头：
    cfg = reloader.refresh(cfg)
"""

from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any, Callable, Iterable


def _signature(paths: Iterable[Path]) -> tuple:
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), None, None))
    return tuple(sig)


class StrategyConfigReloader:
    """按文件签名热重载策略配置；读取失败时保留旧配置，下一轮再试。"""

    def __init__(
        self,
        name: str,
        setting_path: Path,
        loader: Callable[[Path], tuple],
        extra_paths: Iterable[Path] = (),
    ) -> None:
        self.name = name
        self.setting_path = Path(setting_path)
        self.paths = (self.setting_path,) + tuple(Path(p) for p in extra_paths)
        self.loader = loader
        self.sig = _signature(self.paths)
        self._credentials: Any = None

    def refresh(self, current: Any) -> Any:
        sig = _signature(self.paths)
        if sig == self.sig:
            return current

        try:
            login, password, server, mt5_path, fresh = self.loader(self.setting_path)
        except Exception as exc:
            print(f"[{self.name}][配置热读取] 读取失败，沿用旧配置: {exc}")
            return current

        self.sig = sig

        changed: list[str] = []
        if is_dataclass(current) and is_dataclass(fresh):
            for f in fields(fresh):
                if getattr(current, f.name, None) != getattr(fresh, f.name, None):
                    changed.append(f.name)
        elif isinstance(current, dict) and isinstance(fresh, dict):
            keys = set(current) | set(fresh)
            changed = sorted(k for k in keys if current.get(k) != fresh.get(k))

        credentials = (login, password, server, mt5_path)
        if self._credentials is None:
            self._credentials = credentials
        elif credentials != self._credentials:
            self._credentials = credentials
            changed.append("登录凭据/MT5路径（需重启才重连）")

        if changed:
            brief = ", ".join(changed[:24])
            if len(changed) > 24:
                brief += f" ...共{len(changed)}项"
            print(f"[{self.name}][配置热读取] 已生效: {brief}")
            if "dry_run" in changed:
                mode = "DRY（不下真单）" if getattr(fresh, "dry_run", None) else "LIVE（真实下单）"
                print(f"[{self.name}][配置热读取] 下单模式切换为 {mode}")
            if "magic" in changed:
                print(f"[{self.name}][配置热读取] ⚠ magic 已变更，旧 magic 的持仓不会被本策略管理")
        else:
            print(f"[{self.name}][配置热读取] 配置文件已变化，但交易参数无差异")
        return fresh
