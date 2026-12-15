"""Platform-isolated subprocess lifecycle manager for registered strategies."""
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)


class StrategyProcessManager:
    """单个平台专属的策略进程管理器；状态文件与日志目录按平台隔离。"""
    def __init__(self, root_dir: str, platform: str, definitions: dict, *, persist: bool = True):
        if platform not in {"binance", "exness"}:
            raise ValueError(f"未知策略平台: {platform}")
        self.root_dir = Path(root_dir)
        self.platform = platform
        self._lock = threading.Lock()
        self._persist = persist
        self._procs: dict[str, subprocess.Popen] = {}
        self._log_fps: dict[str, object] = {}
        self.log_dir = self.root_dir / "logs" / platform
        self._legacy_log_dir = self.root_dir / "logs" if platform == "exness" else None
        self._state_path = self.root_dir / "runtime" / f"{platform}_strategy_pids.json"
        self._legacy_state_path = self.root_dir / "runtime" / "strategy_pids.json" if platform == "exness" else None
        self._pids: dict[str, int] = self._load_pids()
        self._defs = {
            str(name): {"script": Path(item["script"]), "cwd": Path(item["cwd"])}
            for name, item in definitions.items()
        }
        self._discover_cache: dict = {"ts": 0.0, "data": {}}
        if persist and self._defs and not any(self._pids.get(n) and self._pid_alive(self._pids.get(n)) for n in self._defs):
            found = self._discover_pids()
            if found:
                self._pids.update(found)
                self._save_pids()
                logger.info("%s 策略进程认领: %s", platform, found)

    # ── 进程号持久化 ────────────────────────────────────────────
    def _load_pids(self) -> dict[str, int]:
        try:
            state_path = self._state_path
            if not state_path.exists() and self._legacy_state_path and self._legacy_state_path.exists():
                state_path = self._legacy_state_path
            data = json.loads(state_path.read_text(encoding="utf-8"))
            return {str(k): int(v) for k, v in data.items() if v}
        except Exception:
            return {}

    def _save_pids(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._pids, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except Exception as e:
            logger.warning("写入策略进程号失败: %s", e)

    def _log_path(self, name: str, *, for_write: bool = False) -> Path:
        current = self.log_dir / f"{name}.log"
        if not for_write and not current.exists() and self._legacy_log_dir:
            legacy = self._legacy_log_dir / f"{name}.log"
            if legacy.exists():
                return legacy
        return current

    def _strategy_process(self, name: str, pid: int | None):
        """Return (identity, process); None means identity could not be verified."""
        if not pid:
            return False, None
        try:
            import psutil
        except ImportError:
            return None, None
        try:
            proc = psutil.Process(int(pid))
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                return False, None
            if proc.name().lower() not in ("python.exe", "python", "python3", "pythonw.exe"):
                return False, None
            args = proc.cmdline()
            index = 1
            while index < len(args) and args[index] in ("-u", "-B", "-E", "-s", "-S", "-I"):
                index += 1
            if index >= len(args) or args[index].startswith("-"):
                return False, None
            script = Path(args[index])
            if not script.is_absolute():
                script = Path(proc.cwd()) / script
            actual = os.path.normcase(os.path.realpath(script))
            expected = os.path.normcase(os.path.realpath(self._defs[name]["script"]))
            return actual == expected, proc
        except psutil.NoSuchProcess:
            return False, None
        except (psutil.AccessDenied, psutil.ZombieProcess, OSError, ValueError):
            return None, None

    @staticmethod
    def _pid_alive(pid: int | None) -> bool | None:
        """判断进程是否还活着。优先 psutil，取不到再退回 Win32 API。"""
        if not pid:
            return False
        try:
            import psutil

            proc = psutil.Process(int(pid))
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except ImportError:
            pass
        except Exception:
            # psutil.NoSuchProcess / ZombieProcess 都意味着"不在跑"
            try:
                import psutil

                if not psutil.pid_exists(int(pid)):
                    return False
            except Exception:
                pass
            return False

        try:
            if os.name == "nt":
                import ctypes
                from ctypes import wintypes

                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                ERROR_ACCESS_DENIED = 5
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                handle = kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
                )
                if handle:
                    exit_code = wintypes.DWORD()
                    ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                    kernel32.CloseHandle(handle)
                    if ok and exit_code.value == 259:
                        return True
                    if ok:
                        return False
                    return True
                err = ctypes.get_last_error()
                if err == ERROR_ACCESS_DENIED:
                    return True
                return False
            os.kill(int(pid), 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except Exception:
            return None

    @staticmethod
    def _log_times(path: Path) -> tuple[str, str]:
        """从日志尾部解析「最后一条日志时间」与「最后一次信号时间」。

        日志行格式为 [HH:MM:SS] ...，没有日期；用当前时间推断（若晚于现在则算昨天）。
        """
        try:
            with path.open("rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 96 * 1024))
                text = f.read().decode("utf-8", "replace")
            lines = [ln for ln in text.splitlines() if ln.strip()]
        except Exception:
            return "", ""

        now = datetime.now()

        def _parse(line: str) -> str:
            line = line.strip()
            if not line.startswith("["):
                return ""
            ts = line[1:9]
            try:
                hm = datetime.strptime(ts, "%H:%M:%S")
            except ValueError:
                return ""
            dt = now.replace(hour=hm.hour, minute=hm.minute, second=hm.second, microsecond=0)
            if dt > now + timedelta(minutes=2):
                dt -= timedelta(days=1)
            return dt.isoformat(timespec="seconds")

        import re as _re
        pat = _re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]")

        def _parse2(line: str) -> str:
            m = pat.match(line.strip())
            if not m:
                return ""
            try:
                hm = datetime.strptime(m.group(1), "%H:%M:%S")
            except ValueError:
                return ""
            dt = now.replace(hour=hm.hour, minute=hm.minute, second=hm.second, microsecond=0)
            if dt > now + timedelta(minutes=2):
                dt -= timedelta(days=1)
            return dt.isoformat(timespec="seconds")

        last_log = ""
        for ln in reversed(lines[-120:]):
            last_log = _parse2(ln)
            if last_log:
                break

        last_signal = ""
        for ln in reversed(lines[-600:]):
            if "★ 信号" not in ln:
                continue
            last_signal = _parse2(ln)
            if last_signal:
                break
        return last_log, last_signal

    def _discover_cached(self, ttl: float = 10.0) -> dict[str, int]:
        """带 TTL 的进程扫描，避免每次状态轮询都拉起一次 PowerShell。"""
        now = time.time()
        cache = self._discover_cache
        if now - cache["ts"] < ttl:
            return cache["data"]
        data = self._discover_pids()
        self._discover_cache = {"ts": now, "data": data}
        return data

    def _discover_pids(self) -> dict[str, int]:
        """扫描 python 进程命令行，找出正在跑的策略脚本（pid 文件丢失时认领用）。"""
        out: dict[str, int] = {}
        script_names = [
            (name, str(Path(d["script"]).resolve()).lower())
            for name, d in self._defs.items()
        ]
        try:
            import psutil

            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    info = proc.info
                    if (info.get("name") or "").lower() not in ("python.exe", "python", "pythonw.exe"):
                        continue
                    cl = " ".join(info.get("cmdline") or [])
                    low = cl.lower()
                    if " -c " in low or ' -c "' in low:
                        continue
                    for name, fname in script_names:
                        if fname in low:
                            out[name] = int(info["pid"])
                            break
                except Exception:
                    continue
            return out
        except ImportError:
            pass

        if os.name != "nt":
            return out

        ps = (
            'Get-CimInstance Win32_Process -Filter "Name=' + chr(39) + 'python.exe' + chr(39) + '" | '
            "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
        )
        try:
            proc = subprocess.run(
                ["power" + "shell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=25,
            )
            raw = proc.stdout or ""
        except Exception as e:
            logger.warning("扫描策略进程失败: %s", e)
            return out

        try:
            data = json.loads(raw) if raw.strip() else []
            if isinstance(data, dict):
                data = [data]
        except json.JSONDecodeError:
            logger.warning("扫描策略进程输出解析失败")
            return out

        for item in data:
            cmd = str(item.get("CommandLine") or "")
            low = cmd.lower()
            pid = item.get("ProcessId")
            if not low or not pid or " -c " in low or ' -c "' in low:
                continue
            for name, fname in script_names:
                if fname in low:
                    out[name] = int(pid)
                    break
        return out

    @staticmethod
    def _log_times(path: Path) -> tuple[str, str]:
        """从日志尾部解析「最后一条日志时间」与「最后一次信号时间」。

        日志行格式为 [HH:MM:SS] ...，没有日期；用当前时间推断（若晚于现在则算昨天）。
        """
        try:
            with path.open("rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 96 * 1024))
                text = f.read().decode("utf-8", "replace")
            lines = [ln for ln in text.splitlines() if ln.strip()]
        except Exception:
            return "", ""

        now = datetime.now()

        def _parse(line: str) -> str:
            line = line.strip()
            if not line.startswith("["):
                return ""
            ts = line[1:9]
            try:
                hm = datetime.strptime(ts, "%H:%M:%S")
            except ValueError:
                return ""
            dt = now.replace(hour=hm.hour, minute=hm.minute, second=hm.second, microsecond=0)
            if dt > now + timedelta(minutes=2):
                dt -= timedelta(days=1)
            return dt.isoformat(timespec="seconds")

        import re as _re
        pat = _re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]")

        def _parse2(line: str) -> str:
            m = pat.match(line.strip())
            if not m:
                return ""
            try:
                hm = datetime.strptime(m.group(1), "%H:%M:%S")
            except ValueError:
                return ""
            dt = now.replace(hour=hm.hour, minute=hm.minute, second=hm.second, microsecond=0)
            if dt > now + timedelta(minutes=2):
                dt -= timedelta(days=1)
            return dt.isoformat(timespec="seconds")

        last_log = ""
        for ln in reversed(lines[-120:]):
            last_log = _parse2(ln)
            if last_log:
                break

        last_signal = ""
        for ln in reversed(lines[-600:]):
            if "★ 信号" not in ln:
                continue
            last_signal = _parse2(ln)
            if last_signal:
                break
        return last_log, last_signal

    def list_status(self, persist: bool = True, *, cache_discovery: bool = False) -> dict:
        """查询策略状态。

        persist=False 供只读调用方（如 AI 研判）使用：跳过 PID 文件回写，
        让这次查询在文件系统层面也真正无副作用。默认 True 保持原有调用方行为。
        """
        with self._lock:
            out = {}
            for name, d in self._defs.items():
                p = self._procs.get(name)
                running = bool(p and p.poll() is None)
                pid = p.pid if running else None
                identity_unknown = False
                if not running:
                    saved = self._pids.get(name)
                    identity, _ = self._strategy_process(name, saved)
                    if identity is False:
                        discovered = self._discover_cached() if cache_discovery else self._discover_pids()
                        found = discovered.get(name)
                        identity, _ = self._strategy_process(name, found)
                        saved = found
                        if identity is True:
                            self._pids[name] = found
                    if identity is True:
                        running, pid = True, int(saved)
                    elif identity is None:
                        identity_unknown = True
                    else:
                        self._pids.pop(name, None)

                log_path = self._log_path(name)
                last_log, last_signal = self._log_times(log_path)
                # 日志里常有 "[持仓]" 这类无时间前缀的行，取不到就退回文件 mtime
                try:
                    mtime = log_path.stat().st_mtime
                    if not last_log:
                        last_log = datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
                except OSError:
                    mtime = None

                # 运行中但 3 分钟没有新日志 → 视为卡住
                stale = False
                stale_seconds = None
                if running:
                    try:
                        ref = datetime.fromtimestamp(mtime) if mtime else datetime.fromisoformat(last_log)
                        delta = (datetime.now() - ref).total_seconds()
                        stale_seconds = int(delta)
                        stale = delta > 180
                    except (TypeError, ValueError):
                        pass

                out[name] = {
                    "running": running,
                    "identity_unknown": identity_unknown,
                    "pid": pid,
                    "script": str(d["script"]),
                    "log": str(log_path),
                    "last_log_at": last_log,
                    "last_signal_at": last_signal,
                    "stale": stale,
                    "stale_seconds": stale_seconds,
                }
            if self._defs and self._persist and persist:
                self._save_pids()
            return out

    def _resolve_child_pid(self, name: str, proc: subprocess.Popen, timeout: float = 6.0) -> int:
        """返回子进程的真实 pid。

        Windows 上 conda 的 python.exe 有时只是启动器：Popen 拿到的是它的 pid，
        真正的策略进程是它再拉起的子进程。启动器退出后 pid 就失效，
        所以这里主动轮询＋按命令行扫描，取到真正在跑的那个。
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is None:
                # 直接父进程还活着，通常就是它
                return int(proc.pid)
            found = self._discover_pids()
            pid = found.get(name)
            identity, _ = self._strategy_process(name, pid)
            if identity is True or (identity is None and pid and self._pid_alive(pid)):
                return int(pid)
            time.sleep(0.4)

        found = self._discover_pids()
        pid = found.get(name)
        identity, _ = self._strategy_process(name, pid)
        if identity is True or (identity is None and pid and self._pid_alive(pid)):
            return int(pid)
        return int(proc.pid)

    def start(self, name: str) -> dict:
        if name not in self._defs:
            raise ValueError(f"未知策略: {name}")
        with self._lock:
            running_p = self._procs.get(name)
            if running_p is not None and running_p.poll() is None:
                raise RuntimeError(f"{name} 已在运行 (pid={running_p.pid})")
            saved = self._pids.get(name)
            identity, _ = self._strategy_process(name, saved)
            if identity is None:
                raise RuntimeError(f"无法确认 {name} 进程 {saved} 的身份，拒绝重复启动")
            if identity is True:
                self._procs.pop(name, None)
                return {"name": name, "status": "already_running", "pid": int(saved),
                        "log": str(self._log_path(name))}
            p = self._procs.get(name)
            if p and p.poll() is None:
                return {"name": name, "status": "already_running", "pid": p.pid}
            # 后端重启前拉起的进程还活着 → 视为已在运行，绝不重复开一份
            # 落盘记录失效时强制扫一次（不用缓存），避免"其实在跑却又起一份"的双开
            found = self._discover_pids().get(name)
            identity, _ = self._strategy_process(name, found)
            if identity is None:
                raise RuntimeError(f"无法确认 {name} 进程 {found} 的身份，拒绝重复启动")
            if identity is True:
                self._pids[name] = int(found)
                self._save_pids()
                return {"name": name, "status": "already_running", "pid": int(found),
                        "log": str(self._log_path(name))}

            d = self._defs[name]
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self._log_path(name, for_write=True)
            script = Path(d["script"])

            # 直接拉起（不要再套一层助手进程）：本机环境下进程嵌套到第三层会被拒绝（返回码 5）
            env_spawn = os.environ.copy()
            env_spawn["PYTHONUNBUFFERED"] = "1"
            env_spawn["PYTHONIOENCODING"] = "utf-8"
            for _k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
                env_spawn.pop(_k, None)

            base_flags = 0
            if os.name == "nt":
                base_flags = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "DETACHED_PROCESS", 0)
                )
            BREAKAWAY = 0x01000000

            real_pid = None
            last_err = ""
            for attempt in range(1, 4):
                fp = open(log_path, "a", encoding="utf-8", errors="replace")
                proc = None
                try:
                    proc = subprocess.Popen(
                        [sys.executable, "-u", str(script), "--setting", str(self.root_dir / "setting.json")],
                        cwd=str(d["cwd"]),
                        stdin=subprocess.DEVNULL,
                        stdout=fp,
                        stderr=subprocess.STDOUT,
                        env=env_spawn,
                        creationflags=base_flags | BREAKAWAY if os.name == "nt" else 0,
                    )
                except OSError as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                    try:
                        proc = subprocess.Popen(
                            [sys.executable, "-u", str(script), "--setting", str(self.root_dir / "setting.json")],
                            cwd=str(d["cwd"]),
                            stdin=subprocess.DEVNULL,
                            stdout=fp,
                            stderr=subprocess.STDOUT,
                            env=env_spawn,
                            creationflags=base_flags,
                        )
                    except Exception as exc2:
                        last_err = f"{type(exc2).__name__}: {exc2}"
                        proc = None
                finally:
                    try:
                        fp.close()
                    except Exception:
                        pass

                # 给策略 1.5 秒连 MT5，再确认进程真的活着（避免"假成功"）
                time.sleep(1.5)
                if proc is not None:
                    real_pid = proc.pid
                    if proc.poll() is None:
                        break
                    last_err = f"子进程立即退出 rc={proc.poll()}"
                logger.warning("策略 %s 第 %s 次启动未成功（pid=%s %s）", name, attempt, real_pid, last_err)
                real_pid = None
                time.sleep(2.5)

            identity, _ = self._strategy_process(name, real_pid)
            if not real_pid or (identity is not True and not (identity is None and self._pid_alive(real_pid))):
                logger.error("策略 %s 启动失败：%s", name, last_err)
                raise RuntimeError(f"{name} 启动失败：{last_err or '子进程未存活'}。日志：{log_path}")

            # 直接拉起（脱离 Job），不归本进程托管；进程号落盘，状态由扫描认领
            self._procs.pop(name, None)
            self._pids[name] = int(real_pid)
            self._save_pids()
            return {"name": name, "status": "started", "pid": int(real_pid), "log": str(log_path)}

    def stop(self, name: str) -> dict:
        if name not in self._defs:
            raise ValueError(f"未知策略: {name}")
        with self._lock:
            p = self._procs.get(name)
            if not p or p.poll() is not None:
                # 后端重启后接管：按落盘的进程号终止
                saved = self._pids.get(name)
                identity, process = self._strategy_process(name, saved)
                if identity is None:
                    raise RuntimeError(f"无法确认 {name} 进程 {saved} 的身份，拒绝停止")
                if identity is False:
                    # 接管来的进程可能没有落盘记录，扫一次再杀，否则"停止"点了没反应
                    saved = self._discover_pids().get(name)
                    identity, process = self._strategy_process(name, saved)
                if identity is None:
                    raise RuntimeError(f"无法确认 {name} 进程 {saved} 的身份，拒绝停止")
                if identity is True:
                    try:
                        # psutil checks PID reuse against the process creation time.
                        process.kill()
                        process.wait(timeout=5)
                    except Exception as e:
                        raise RuntimeError(f"{name} 停止失败：无法安全终止进程 {saved}: {e}") from e
                    self._procs.pop(name, None)
                    self._pids.pop(name, None)
                    self._save_pids()
                    return {"name": name, "status": "stopped", "pid": None,
                            "log": str(self._log_path(name))}
                self._pids.pop(name, None)
                self._save_pids()
                return {"name": name, "status": "not_running", "pid": None}
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()

            fp = self._log_fps.pop(name, None)
            if fp:
                try:
                    fp.flush()
                    fp.close()
                except Exception:
                    pass

            return {"name": name, "status": "stopped", "pid": None, "log": str(self._log_path(name))}
