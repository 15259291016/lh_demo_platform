import asyncio
import json
import logging
from datetime import datetime, timedelta
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from binance_service import BinanceService
from exness_service import ExnessService
from schemas import TradeRequest, TradeResponse
from schemas_auth import BinanceLoginRequest, ExnessLoginRequest, LoginResponse
from schemas_exness import ExnessTradeRequest, ExnessTradeResponse
from stats_service import StrategyStatsService

import daily_risk  # 单日止盈止损共享模块（路径由 exness_service 注入）
import trade_sl_tp  # 单笔止损止盈共享模块
import lot_size  # 手数模式（自动 / 自定义）共享模块
import donchian_config  # 严格唐奇安策略独立配置

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Quant Demo API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5176", "http://127.0.0.1:5176"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
bnb = BinanceService()
exn = ExnessService(ROOT_DIR)

AUTH_STATE = {
    "binance": {"logged_in": False, "username": ""},
    "exness": {"logged_in": False, "username": "", "server": ""},
}


def _exness_locked() -> bool:
    # 未登录 Exness 时禁止触碰任何 exness 数据接口。
    # 这些接口内部 _ensure_connected() 会调 mt5.initialize(path=...)，
    # 而该调用在终端未运行时会自动拉起 terminal64.exe —— 必须在此之前挡住。
    return not bool(AUTH_STATE["exness"]["logged_in"])


@app.middleware("http")
async def exness_auth_guard(request: Request, call_next):
    path = request.url.path
    # health 只是存活探测，不碰 MT5，放行；登录接口本身在 /api/auth 下，不在此列
    # 策略接口同样是纯进程管理（启停子进程、读日志），不调 mt5.initialize，
    # 放行后币安平台未登录 Exness 也能管理 BTC 策略，且不会拉起 terminal64.exe
    if (
        path.startswith("/api/exness/")
        and path != "/api/exness/health"
        and not path.startswith("/api/exness/strategies/")
        and _exness_locked()
    ):
        return JSONResponse(status_code=401, content={"detail": "Exness 未登录，拒绝访问（未连接 MT5）"})
    return await call_next(request)


class StrategyProcessManager:
    def __init__(self, root_dir: str):
        self.root_dir = Path(root_dir)
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._log_fps: dict[str, object] = {}
        self.log_dir = self.root_dir / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        # 进程号落盘：后端重启后仍能识别「策略已在跑」，避免点启动再起一份造成双开仓
        self._state_path = self.root_dir / "runtime" / "strategy_pids.json"
        self._pids: dict[str, int] = self._load_pids()
        self._defs = {
            "gold_trade": {
                "script": self.root_dir / "strategies" / "gold_trade" / "gold_trade.py",
                "cwd": self.root_dir / "strategies" / "gold_trade",
            },
            "gold_box_hedge": {
                "script": self.root_dir / "strategies" / "gold_trade" / "gold_box_hedge.py",
                "cwd": self.root_dir / "strategies" / "gold_trade",
            },
            "gold_donchian": {
                "script": self.root_dir / "strategies" / "gold_trade" / "gold_donchian.py",
                "cwd": self.root_dir / "strategies" / "gold_trade",
            },
            "gold_score_gate": {
                "script": self.root_dir / "strategies" / "gold_trade" / "gold_score_gate.py",
                "cwd": self.root_dir / "strategies" / "gold_trade",
            },
            # BTC 策略：H1 主策略 + M5 剥头皮，配置分别在 EXNESS_BTC / EXNESS_BTC_SCALP
            "btc_trade": {
                "script": self.root_dir / "strategies" / "btc_trade" / "btc_trade.py",
                "cwd": self.root_dir / "strategies" / "btc_trade",
            },
            "btc_scalp": {
                "script": self.root_dir / "strategies" / "btc_trade" / "btc_scalp.py",
                "cwd": self.root_dir / "strategies" / "btc_trade",
            },
        }
        self._discover_cache: dict = {"ts": 0.0, "data": {}}
        # pid 文件丢了（例如被强行杀掉）时，扫描已在跑的进程认领回来，避免误判"已停止"后重复启动
        if not any(self._pids.get(n) and self._pid_alive(self._pids.get(n)) for n in self._defs):
            found = self._discover_pids()
            if found:
                self._pids.update(found)
                self._save_pids()
                logger.info("策略进程认领: %s", found)

    # ── 进程号持久化 ────────────────────────────────────────────
    def _load_pids(self) -> dict[str, int]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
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
        if cache["data"] and now - cache["ts"] < ttl:
            return cache["data"]
        data = self._discover_pids()
        self._discover_cache = {"ts": now, "data": data}
        return data

    def _discover_pids(self) -> dict[str, int]:
        """扫描 python 进程命令行，找出正在跑的策略脚本（pid 文件丢失时认领用）。"""
        out: dict[str, int] = {}
        script_names = [
            (name, Path(d["script"]).name.lower())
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

    def list_status(self) -> dict:
        with self._lock:
            out = {}
            for name, d in self._defs.items():
                p = self._procs.get(name)
                running = bool(p and p.poll() is None)
                pid = p.pid if running else None
                if not running:
                    saved = self._pids.get(name)
                    if not saved:
                        # pid 文件里没有：低频扫一次，把还在跑的进程认领回来
                        cand = self._discover_cached().get(name)
                        if cand and self._pid_alive(cand):
                            saved = cand
                            self._pids[name] = cand
                    alive = self._pid_alive(saved)
                    if alive is False and saved:
                        # 落盘 pid 失效但真正的进程还在（例如手工拉起后又被接管）
                        found = self._discover_pids().get(name)
                        if found and self._pid_alive(found):
                            saved = found
                            self._pids[name] = found
                            alive = True
                    # 只有「查询失败/超时」时才用日志新鲜度兜底；
                    # 明确查到进程不存在则直接判死，否则会出现"死了还显示运行中"。
                    if alive is None and saved:
                        try:
                            fresh = (
                                time.time()
                                - (self.log_dir / f"{name}.log").stat().st_mtime
                            ) < 180
                        except OSError:
                            fresh = False
                        if fresh:
                            alive = True
                            logger.debug("PID %s 未通过 tasklist 校验，但日志仍在更新，按运行中处理", saved)
                    if alive:
                        running, pid = True, int(saved)
                    else:
                        self._pids.pop(name, None)

                log_path = self.log_dir / f"{name}.log"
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
                    "pid": pid,
                    "script": str(d["script"]),
                    "log": str(log_path),
                    "last_log_at": last_log,
                    "last_signal_at": last_signal,
                    "stale": stale,
                    "stale_seconds": stale_seconds,
                }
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
            if pid and self._pid_alive(pid):
                return int(pid)
            time.sleep(0.4)

        found = self._discover_pids()
        pid = found.get(name)
        if pid:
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
            if self._pid_alive(saved):
                self._procs.pop(name, None)
                return {"name": name, "status": "already_running", "pid": int(saved),
                        "log": str(self.log_dir / f"{name}.log")}
            p = self._procs.get(name)
            if p and p.poll() is None:
                return {"name": name, "status": "already_running", "pid": p.pid}
            # 后端重启前拉起的进程还活着 → 视为已在运行，绝不重复开一份
            saved = self._pids.get(name)
            if self._pid_alive(saved):
                return {"name": name, "status": "already_running", "pid": int(saved)}
            # 落盘记录失效时强制扫一次（不用缓存），避免"其实在跑却又起一份"的双开
            found = self._discover_pids().get(name)
            if found and self._pid_alive(found):
                self._pids[name] = int(found)
                self._save_pids()
                return {"name": name, "status": "already_running", "pid": int(found),
                        "log": str(self.log_dir / f"{name}.log")}

            d = self._defs[name]
            log_path = self.log_dir / f"{name}.log"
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

            if not real_pid or not self._pid_alive(real_pid):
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
                if not self._pid_alive(saved):
                    # 接管来的进程可能没有落盘记录，扫一次再杀，否则"停止"点了没反应
                    saved = self._discover_cached().get(name)
                if self._pid_alive(saved):
                    try:
                        # 优先用 psutil 直接 kill：不依赖外部 taskkill，出错能拿到真实原因
                        import psutil as _ps

                        _pr = _ps.Process(int(saved))
                        _pr.kill()
                        _pr.wait(timeout=5)
                    except Exception as e:
                        logger.warning("psutil 停止失败 %s(%s): %s，改用 taskkill", name, saved, e)
                        try:
                            if os.name == "nt":
                                subprocess.run(["taskkill", "/PID", str(int(saved)), "/F"],
                                               capture_output=True, text=True,
                                               encoding="utf-8", errors="replace", timeout=10)
                            else:
                                os.kill(int(saved), 15)
                        except Exception as e2:
                            logger.warning("按进程号停止策略失败 %s(%s): %s", name, saved, e2)
                    for _ in range(10):
                        if not self._pid_alive(saved):
                            break
                        time.sleep(0.3)
                    self._procs.pop(name, None)
                    self._pids.pop(name, None)
                    self._save_pids()
                    alive = self._pid_alive(saved)
                    if alive:
                        raise RuntimeError(f"{name} 停止失败：进程 {saved} 仍在运行")
                    return {"name": name, "status": "stopped", "pid": None,
                            "log": str(self.log_dir / f"{name}.log")}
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

            return {"name": name, "status": "stopped", "pid": None, "log": str(self.log_dir / f"{name}.log")}


strategy_mgr = StrategyProcessManager(ROOT_DIR)
stats_svc = StrategyStatsService(exn, ROOT_DIR)


def _raise(e: Exception, status: int = 502, prefix: str = "请求失败") -> None:
    logger.error("%s: %s", prefix, e)
    raise HTTPException(status_code=status, detail=f"{prefix}: {e}")


# ══════════════════════════════════════════════════════════════════════
# Binance 路由
# ══════════════════════════════════════════════════════════════════════

@app.post("/api/auth/binance/login", response_model=LoginResponse)
def binance_login(req: BinanceLoginRequest) -> LoginResponse:
    # Demo 验证：仅校验非空，可替换为真实用户体系
    if not req.username.strip() or not req.password.strip():
        raise HTTPException(status_code=400, detail="Binance 用户名或密码不能为空")
    AUTH_STATE["binance"] = {"logged_in": True, "username": req.username.strip()}
    return LoginResponse(ok=True, system="binance")


@app.post("/api/auth/exness/login", response_model=LoginResponse)
def exness_login(req: ExnessLoginRequest) -> LoginResponse:
    login = (req.username or "").strip()
    password = (req.password or "").strip()
    server = (req.server or "").strip()

    if not login or not password or not server:
        raise HTTPException(status_code=400, detail="Exness 用户名/密码/服务器不能为空")
    if not login.isdigit():
        raise HTTPException(status_code=400, detail="Exness 用户名必须是纯数字账户号")

    try:
        exn.apply_runtime_login(login=login, password=password, server=server)
        AUTH_STATE["exness"] = {
            "logged_in": True,
            "username": login,
            "server": server,
        }
        return LoginResponse(ok=True, system="exness")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Exness 登录验证失败")
        raise HTTPException(status_code=401, detail=f"Exness 登录验证失败: {e}")


@app.get("/api/auth/exness/credential-status")
def exness_credential_status() -> dict:
    """只报告 setting.json 是否配置了 Exness 凭证；绝不返回密码内容。"""
    cfg = exn.cfg or {}
    login = str(cfg.get("login") or "").strip()
    password = str(cfg.get("password") or "").strip()
    server = str(cfg.get("server") or "").strip()
    return {
        "ok": True,
        "credentials": {
            "configured": bool(login and password and server),
            "login": login,
            "server": server,
        },
    }


@app.post("/api/auth/exness/auto-login", response_model=LoginResponse)
def exness_auto_login() -> LoginResponse:
    """Exness 免登录：直接用 setting.json 中配置的账号密码连接 MT5。"""
    cfg = exn.cfg or {}
    login = str(cfg.get("login") or "").strip()
    password = str(cfg.get("password") or "").strip()
    server = str(cfg.get("server") or "").strip()
    if not (login and password and server):
        raise HTTPException(status_code=400, detail="setting.json 未配置完整的 EXNESS 账号/密码/服务器")
    if not login.isdigit():
        raise HTTPException(status_code=400, detail="EXNESS login 必须是纯数字账户号")
    try:
        exn.apply_runtime_login(login=login, password=password, server=server)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Exness 免登录失败")
        raise HTTPException(status_code=401, detail=f"Exness 免登录失败: {e}")
    AUTH_STATE["exness"] = {"logged_in": True, "username": login, "server": server}
    return LoginResponse(ok=True, system="exness")


@app.get("/api/auth/status")
def auth_status() -> dict:
    return {"ok": True, "auth": AUTH_STATE}


@app.post("/api/auth/logout")
def auth_logout() -> dict:
    AUTH_STATE["binance"] = {"logged_in": False, "username": ""}
    AUTH_STATE["exness"] = {"logged_in": False, "username": "", "server": ""}
    return {"ok": True}


@app.get("/api/health")
def health(mode: str = Query(default="testnet")) -> dict:
    return {"ok": True, "mode": bnb.normalize_mode(mode)}


@app.get("/api/binance/key-status")
def binance_key_status() -> dict:
    """只报告各模式是否配置了密钥（布尔值），绝不返回密钥内容。"""
    settings = bnb.settings or {}
    result = {}
    for mode in ("testnet", "mainnet"):
        section = settings.get(mode.upper(), {}) or {}
        # 同时接受 setting.json 与环境变量两条来源，和 _load_keys_by_mode 保持一致
        env_key = os.getenv("BINANCE_TESTNET_API_KEY" if mode == "testnet" else "BINANCE_MAINNET_API_KEY", "")
        env_secret = os.getenv(
            "BINANCE_TESTNET_SECRET_KEY" if mode == "testnet" else "BINANCE_MAINNET_SECRET_KEY", ""
        )
        result[mode] = bool(
            (section.get("API_Key") or env_key) and (section.get("Secret_Key") or env_secret)
        )
    result["default"] = bnb.normalize_mode(None)
    result["any"] = result["testnet"] or result["mainnet"]
    return {"ok": True, "keys": result}


@app.get("/api/account")
def account_info(mode: str = Query(default="testnet")) -> dict:
    try:
        return bnb.get_account_info(mode=mode)
    except Exception as e:
        _raise(e, 502, "账户接口请求失败")


@app.get("/api/profit")
def profit(symbol: str = Query(default="BTCUSDT"), mode: str = Query(default="testnet")) -> dict:
    try:
        return bnb.get_profit_summary(symbol=symbol, mode=mode)
    except Exception as e:
        _raise(e, 502, "盈亏接口请求失败")


@app.get("/api/price")
def price(symbol: str = Query(default="BTCUSDT"), mode: str = Query(default="testnet")) -> dict:
    try:
        return bnb.get_symbol_price(symbol=symbol, mode=mode)
    except Exception as e:
        _raise(e, 502, "行情接口请求失败")


@app.post("/api/trade", response_model=TradeResponse)
def trade(
    req: TradeRequest,
    paper: bool = Query(default=True),
    mode: str = Query(default="testnet"),
) -> TradeResponse:
    try:
        result = bnb.create_market_order(
            symbol=req.symbol, side=req.side, quantity=req.quantity, paper=paper, mode=mode
        )
        return TradeResponse(**result)
    except Exception as e:
        _raise(e, 502, "下单失败")


@app.get("/api/klines")
def klines(
    symbol: str = Query(default="BTCUSDT"),
    interval: str = Query(default="1h"),
    limit: int = Query(default=200, ge=10, le=1000),
    mode: str = Query(default="testnet"),
) -> list[dict]:
    try:
        return bnb.get_klines(symbol=symbol, interval=interval, limit=limit, mode=mode)
    except Exception as e:
        _raise(e, 502, "K线接口请求失败")


@app.get("/api/trades")
def trades(
    symbol: str = Query(default="BTCUSDT"),
    limit: int = Query(default=20, ge=1, le=100),
    mode: str = Query(default="testnet"),
) -> list[dict]:
    try:
        return bnb.get_recent_trades(symbol=symbol, limit=limit, mode=mode)
    except Exception as e:
        _raise(e, 502, "成交记录请求失败")


@app.websocket("/ws/account")
async def account_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    active_mode = bnb.normalize_mode(websocket.query_params.get("mode", "testnet"))
    logger.info("WS /ws/account 已连接，mode=%s", active_mode)
    try:
        while True:
            try:
                account = await asyncio.to_thread(bnb.get_account_info, active_mode)
                await websocket.send_json({"type": "account", "data": account})
            except WebSocketDisconnect:
                logger.info("WS /ws/account 客户端主动断开")
                break
            except RuntimeError as e:
                logger.info("WS /ws/account 已关闭，停止推送: %s", e)
                break
            except Exception as e:
                logger.warning("WS 账户推送失败: %s", e)
                try:
                    await websocket.send_json({"type": "error", "message": f"账户推送失败: {e}"})
                except Exception:
                    break
            await asyncio.sleep(5)
    except WebSocketDisconnect:
        logger.info("WS /ws/account 已断开")


# ══════════════════════════════════════════════════════════════════════
# Exness / MT5 路由
# ══════════════════════════════════════════════════════════════════════

@app.get("/api/exness/health")
def exness_health() -> dict:
    return {"ok": True, "platform": "exness", "mt5_available": exn._connected or True}


@app.get("/api/exness/account")
def exness_account() -> dict:
    try:
        return exn.get_account_info()
    except Exception as e:
        _raise(e, 502, "Exness 账户接口请求失败")


@app.get("/api/exness/klines")
def exness_klines(
    symbol: str = Query(default="EURUSDm"),
    timeframe: str = Query(default="M5"),
    bars: int = Query(default=200, ge=10, le=1000),
) -> list[dict]:
    try:
        return exn.get_klines(symbol=symbol, timeframe=timeframe, bars=bars)
    except Exception as e:
        _raise(e, 502, "Exness K线接口请求失败")


@app.get("/api/exness/signal")
def exness_signal(
    symbol: str = Query(default="EURUSDm"),
    timeframe: str = Query(default="M5"),
) -> dict:
    try:
        return exn.get_signal(symbol=symbol, timeframe=timeframe)
    except Exception as e:
        _raise(e, 502, "Exness 信号接口请求失败")


@app.get("/api/exness/positions")
def exness_positions(symbol: str | None = Query(default=None)) -> list[dict]:
    try:
        return exn.get_positions(symbol=symbol)
    except Exception as e:
        _raise(e, 502, "Exness 持仓接口请求失败")


@app.post("/api/exness/trade", response_model=ExnessTradeResponse)
def exness_trade(req: ExnessTradeRequest) -> ExnessTradeResponse:
    try:
        result = exn.place_order(
            symbol=req.symbol, side=req.side, lot=req.lot, dry_run=req.dry_run
        )
        return ExnessTradeResponse(**result)
    except Exception as e:
        _raise(e, 502, "Exness 下单失败")


@app.post("/api/exness/positions/{ticket}/close")
def exness_close_position(ticket: int) -> dict:
    try:
        return exn.close_position(ticket)
    except Exception as e:
        _raise(e, 502, "Exness 平仓失败")


@app.post("/api/exness/positions/close-all")
def exness_close_all(symbol: str = Query(default="XAUUSDm")) -> dict:
    try:
        return exn.close_all_by_symbol(symbol)
    except Exception as e:
        _raise(e, 502, "Exness 全平失败")


@app.get("/api/exness/grid/status")
def exness_grid_status() -> dict:
    try:
        return exn.get_grid_status()
    except Exception as e:
        _raise(e, 502, "网格状态接口请求失败")


EXNESS_TICK_LOCK = asyncio.Lock()


@app.websocket("/ws/exness/tick")
async def exness_tick_ws(
    websocket: WebSocket,
    symbol: str = Query(default="XAUUSDm"),
    timeframe: str = Query(default="M5"),
) -> None:
    await websocket.accept()
    # 未登录时直接关闭，避免循环里调用 exn 方法触发 mt5.initialize 拉起终端
    if _exness_locked():
        await websocket.close(code=4401, reason="Exness 未登录")
        return
    logger.info("WS /ws/exness/tick 已连接 symbol=%s tf=%s", symbol, timeframe)

    last_bar_time: int | None = None
    loop_count = 0

    try:
        while True:
            has_position = False
            try:
                loop_count += 1
                last_bar = None
                account_brief = None
                positions = None

                # MT5 调用串行化，避免与策略进程/API并发冲突
                async with EXNESS_TICK_LOCK:
                    tick = await asyncio.to_thread(exn.get_tick, symbol)

                    # 账户/持仓每 100ms 拉取
                    positions = await asyncio.to_thread(exn.get_positions)
                    has_position = len(positions) > 0
                    account_brief = await asyncio.to_thread(exn.get_account_brief)

                    # K线每 100ms 拉取
                    bars = await asyncio.to_thread(exn.get_klines, symbol, timeframe, 2)
                    last_bar = bars[-1] if bars else None
                    if last_bar is not None:
                        bt = int(last_bar.get("time", 0))
                        last_bar_time = bt

                # tick 每轮都推送，保证前端价格持续刷新
                await websocket.send_json({
                    "type": "tick",
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "tick": tick,
                    "last_bar": last_bar,
                    "positions": positions,
                    "has_position": has_position,
                    "account_brief": account_brief,
                })

            except WebSocketDisconnect:
                logger.info("WS /ws/exness/tick 客户端主动断开")
                break
            except RuntimeError as e:
                # MT5 短暂调用失败时不断线，避免前端价格停更
                logger.warning("WS /ws/exness/tick 运行时错误，继续重试: %s", e)
                await asyncio.sleep(0.2)
                continue
            except Exception as e:
                logger.warning("WS Exness tick 推送失败: %s", e)
                try:
                    await websocket.send_json({"type": "error", "message": f"Exness tick 推送失败: {e}"})
                except Exception:
                    break

            # 固定高频推送，保证无持仓时也持续实时刷新
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        logger.info("WS /ws/exness/tick 已断开")


@app.websocket("/ws/exness/grid")
async def exness_grid_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    if _exness_locked():
        await websocket.close(code=4401, reason="Exness 未登录")
        return
    logger.info("WS /ws/exness/grid 已连接")

    last_sig: tuple | None = None
    idle_push_every = 12  # 长时间无变化时兜底推送（约 1.2s）
    idle_count = 0

    try:
        while True:
            try:
                status = await asyncio.to_thread(exn.get_grid_status)

                # 仅在关键字段变化时推送，降低前端抖动并提升“实时感”
                sig = (
                    round(float(status.get("current_price", 0.0)), 2),
                    round(float(status.get("floating_pnl", 0.0)), 2),
                    int(status.get("position_count", 0)),
                    int(status.get("order_count", 0)),
                    round(float(status.get("total_pnl", 0.0)), 2),
                )

                changed = (sig != last_sig)
                if changed or idle_count >= idle_push_every:
                    await websocket.send_json({"type": "grid_status", "data": status})
                    last_sig = sig
                    idle_count = 0
                else:
                    idle_count += 1

            except WebSocketDisconnect:
                logger.info("WS /ws/exness/grid 客户端主动断开")
                break
            except RuntimeError as e:
                logger.info("WS /ws/exness/grid 已关闭，停止推送: %s", e)
                break
            except Exception as e:
                logger.warning("WS Exness 状态推送失败: %s", e)
                try:
                    await websocket.send_json({"type": "error", "message": f"Exness 状态推送失败: {e}"})
                except Exception:
                    break

            # 约 100ms 一轮，高频实时刷新
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        logger.info("WS /ws/exness/grid 已断开")


@app.get("/api/exness/strategies/status")
def exness_strategies_status() -> dict:
    try:
        return {"ok": True, "strategies": strategy_mgr.list_status()}
    except Exception as e:
        _raise(e, 502, "策略状态查询失败")


@app.post("/api/exness/strategies/{name}/start")
def exness_strategy_start(name: str) -> dict:
    try:
        return {"ok": True, **strategy_mgr.start(name)}
    except Exception as e:
        _raise(e, 502, "策略启动失败")


@app.post("/api/exness/strategies/{name}/stop")
def exness_strategy_stop(name: str) -> dict:
    try:
        return {"ok": True, **strategy_mgr.stop(name)}
    except Exception as e:
        _raise(e, 502, "策略停止失败")


@app.get("/api/exness/strategies/{name}/logs")
def exness_strategy_logs(name: str, lines: int = Query(default=80, ge=10, le=500)) -> dict:
    try:
        status = strategy_mgr.list_status()
        if name not in status:
            raise ValueError(f"未知策略: {name}")
        log_path = status[name]["log"]
        p = Path(log_path)
        if not p.exists():
            return {"ok": True, "name": name, "running": status[name]["running"], "lines": []}

        text = p.read_text(encoding="utf-8", errors="ignore")
        arr = text.splitlines()
        tail = arr[-lines:]
        return {"ok": True, "name": name, "running": status[name]["running"], "lines": tail}
    except Exception as e:
        _raise(e, 502, "策略日志读取失败")


@app.get("/api/exness/donchian/config")
def donchian_get() -> dict:
    """读取严格唐奇安策略的独立配置（默认模拟，不发送真实订单）。"""
    try:
        cfg = donchian_config.load_config()
        status = strategy_mgr.list_status().get("gold_donchian", {})
        return {"ok": True, "config": cfg, "running": bool(status.get("running"))}
    except Exception as e:
        _raise(e, 502, "读取唐奇安策略配置失败")


@app.post("/api/exness/donchian/config")
def donchian_save(payload: dict = Body(...)) -> dict:
    """保存配置；真实下单需停止策略并显式二次确认。"""
    current = donchian_config.load_config(force=True)
    if "dry_run" in payload:
        requested = bool(payload["dry_run"])
        running = bool(strategy_mgr.list_status().get("gold_donchian", {}).get("running"))
        if running and requested != bool(current["dry_run"]):
            raise HTTPException(
                status_code=422,
                detail="请先停止唐奇安策略，再切换模拟/真实下单，避免运行中热切换造成意外成交",
            )
        if not requested and bool(current["dry_run"]) and not (
            payload.get("allow_live") is True
            and str(payload.get("live_confirmation") or "").strip().upper() == "LIVE"
        ):
            raise HTTPException(status_code=422, detail="启用真实下单需要明确二次确认")
    try:
        cfg = donchian_config.save_config(payload)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    running = bool(strategy_mgr.list_status().get("gold_donchian", {}).get("running"))
    return {"ok": True, "config": cfg, "running": running}


@app.get("/api/exness/score-gate/config")
def score_gate_get() -> dict:
    """读取评分门槛实验策略的独立配置（默认模拟，不发送真实订单）。"""
    try:
        path = strategy_mgr.root_dir / "runtime" / "gold_score_gate.json"
        cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        status = strategy_mgr.list_status().get("gold_score_gate", {})
        return {"ok": True, "config": cfg, "running": bool(status.get("running"))}
    except Exception as e:
        _raise(e, 502, "读取评分策略配置失败")


@app.post("/api/exness/score-gate/config")
def score_gate_save(payload: dict = Body(...)) -> dict:
    """保存评分门槛；真实下单需停止策略并显式二次确认。"""
    path = strategy_mgr.root_dir / "runtime" / "gold_score_gate.json"
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        current = {}

    if "dry_run" in payload:
        requested = bool(payload["dry_run"])
        running = bool(strategy_mgr.list_status().get("gold_score_gate", {}).get("running"))
        if running and requested != bool(current.get("dry_run", True)):
            raise HTTPException(
                status_code=422,
                detail="请先停止评分策略，再切换模拟/真实下单，避免运行中热切换造成意外成交",
            )
        if not requested and bool(current.get("dry_run", True)) and not (
            payload.get("allow_live") is True
            and str(payload.get("live_confirmation") or "").strip().upper() == "LIVE"
        ):
            raise HTTPException(status_code=422, detail="启用真实下单需要明确二次确认")

    if "min_entry_score" in payload:
        try:
            v = int(payload["min_entry_score"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="评分门槛必须是 0-7 的整数")
        if not 0 <= v <= 7:
            raise HTTPException(status_code=422, detail="评分门槛必须在 0-7 之间")
        payload["min_entry_score"] = v

    try:
        merged = {**current, **payload}
        merged["version"] = 1
        merged["strategy"] = "gold_score_gate"
        merged["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        _raise(e, 502, "保存评分策略配置失败")
    running = bool(strategy_mgr.list_status().get("gold_score_gate", {}).get("running"))
    return {"ok": True, "config": merged, "running": running}


@app.get("/api/exness/stats/summary")
def exness_stats_summary(days: int = Query(default=30, ge=1, le=365)) -> dict:
    """按策略 / 日期聚合的历史盈亏统计。"""
    try:
        return stats_svc.summary(days=days)
    except Exception as e:
        _raise(e, 502, "策略盈亏统计失败")


@app.get("/api/exness/stats/trades")
def exness_stats_trades(
    days: int = Query(default=30, ge=1, le=365),
    strategy: str | None = Query(default=None),
    side: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    refresh: bool = Query(default=False),
) -> dict:
    """按条件查询买/卖成交记录。refresh=true 时跳过 15s 缓存（刚成交后立即取）。"""
    try:
        return stats_svc.trade_list(
            days=days, strategy=strategy, side=side, limit=limit, force=refresh
        )
    except Exception as e:
        _raise(e, 502, "成交记录查询失败")


# ══════════════════════════════════════════════════════════════════════════
# 单日止盈止损（按策略配置，供前端面板读写）
# ══════════════════════════════════════════════════════════════════════════
_PRINCIPAL_CACHE = {"ts": 0.0, "value": 0.0}


def _principal_cached(force: bool = False) -> float:
    now = time.time()
    if not force and _PRINCIPAL_CACHE["value"] > 0 and now - _PRINCIPAL_CACHE["ts"] < 120:
        return _PRINCIPAL_CACHE["value"]
    value = float(exn.get_principal())
    _PRINCIPAL_CACHE.update({"ts": now, "value": value})
    return value


def _build_daily_risk_view() -> dict:
    cfg = daily_risk.load_config(force=True)
    realized_map = exn.get_today_realized_by_magic()
    floating_map = exn.get_floating_by_magic()
    magic_by_name = {name: magic for magic, name in stats_svc.magic_map().items()}

    needs_pct = any(str(e.get("mode", "")).lower() == "principal_pct"
                    for e in cfg["strategies"].values())
    principal = _principal_cached() if needs_pct else 0.0

    rows = []
    for name, entry in cfg["strategies"].items():
        magic = magic_by_name.get(name)
        realized = realized_map.get(int(magic), 0.0) if magic is not None else 0.0
        floating = floating_map.get(int(magic), 0.0) if magic is not None else 0.0
        view = daily_risk.evaluate(name, realized=realized, floating=floating, principal=principal)
        view["magic"] = magic
        rows.append(view)

    # 运行状态一并返回，前端可直接显示
    status = strategy_mgr.list_status()
    running = {k: bool(v.get("running")) for k, v in status.items()}
    for row in rows:
        row["running"] = running.get(row["name"], False)

    return {
        "ok": True,
        "today": daily_risk.today_str(),
        "principal": round(principal, 2),
        "updated_at": cfg.get("updated_at", ""),
        "strategies": rows,
    }


@app.get("/api/exness/risk/daily")
def risk_daily_get() -> dict:
    """读取各策略的单日止盈止损配置与今日盈亏状态。"""
    try:
        return _build_daily_risk_view()
    except Exception as e:
        _raise(e, 502, "读取单日止盈止损状态失败")


@app.post("/api/exness/risk/daily")
def risk_daily_save(payload: dict = Body(...)) -> dict:
    """保存各策略单日止盈止损配置。策略进程下一轮自动读取，无需重启。"""
    strategies = payload.get("strategies")
    if not isinstance(strategies, dict) or not strategies:
        raise HTTPException(status_code=422, detail="strategies 必须是非空对象")

    cleaned: dict[str, dict] = {}
    for name, patch in strategies.items():
        if not isinstance(patch, dict):
            raise HTTPException(status_code=422, detail=f"{name} 配置格式错误")
        item: dict = {}
        if "enabled" in patch:
            item["enabled"] = bool(patch["enabled"])
        if "mode" in patch:
            mode = str(patch["mode"]).lower().strip()
            if mode not in daily_risk.VALID_MODES:
                raise HTTPException(status_code=422, detail=f"{name} 模式仅支持 usd / principal_pct")
            item["mode"] = mode
        for key in ("target", "stop"):
            if key in patch:
                try:
                    item[key] = max(0.0, float(patch[key]))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail=f"{name}.{key} 必须是数字")
        cleaned[str(name)] = item

    try:
        daily_risk.save_config(cleaned)
        return _build_daily_risk_view()
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存单日止盈止损配置失败")


@app.post("/api/exness/risk/daily/resume")
def risk_daily_resume(name: str = Query(..., description="策略名")) -> dict:
    """解除策略当日的止盈/止损锁定，允许继续交易。"""
    cleared = daily_risk.clear_state(name)
    return {"ok": True, "name": name, "cleared": cleared, "today": daily_risk.today_str()}


# ── 单笔（逐笔）止损止盈 ────────────────────────────────────────────────
def _build_trade_risk_view() -> dict:
    """各策略单笔止损止盈配置 + 当前每笔持仓的浮盈与触发线对照。"""
    cfg = trade_sl_tp.load_config(force=True)
    magic_by_name = {name: magic for magic, name in stats_svc.magic_map().items()}

    try:
        positions = exn.get_positions()
    except Exception as e:
        logger.warning("读取持仓失败，单笔风控视图按无持仓返回: %s", e)
        positions = []

    meta_cache: dict[str, dict] = {}
    status = strategy_mgr.list_status()
    running = {k: bool(v.get("running")) for k, v in status.items()}

    rows = []
    for name, entry in cfg["strategies"].items():
        magic = magic_by_name.get(name)
        my_pos = [p for p in positions
                  if (magic is None or int(p.get("magic", 0)) == int(magic))]
        pos_rows = []
        for p in my_pos:
            sym = p.get("symbol", "")
            if sym not in meta_cache:
                try:
                    meta_cache[sym] = exn.symbol_meta(sym)
                except Exception as e:
                    logger.warning("读取品种参数失败 %s: %s", sym, e)
                    meta_cache[sym] = {}
            sm = trade_sl_tp.sym_meta(meta_cache.get(sym, {}))
            ev = trade_sl_tp.evaluate(entry, float(p.get("profit", 0)), float(p.get("volume", 0)), sm)
            pos_rows.append({
                "ticket": p.get("ticket"),
                "symbol": sym,
                "type": p.get("type"),
                "volume": p.get("volume"),
                "price_open": p.get("price_open"),
                "price_current": p.get("price_current"),
                "profit": p.get("profit"),
                "sl": p.get("sl"),
                "tp": p.get("tp"),
                "stop_usd": ev["stop_usd"],
                "target_usd": ev["target_usd"],
                "status": ev["status"],
                "server_protected": bool(float(p.get("sl") or 0) > 0 or float(p.get("tp") or 0) > 0),
            })
        item = dict(entry)
        item["name"] = name
        item["magic"] = magic
        item["running"] = running.get(name, False)
        item["positions"] = pos_rows
        item["position_count"] = len(pos_rows)
        # 兜底摘要：把「USD 口径」在 0.01 手、0.1 手下的实际价差算出来，方便判断松紧
        meta = next(iter(meta_cache.values()), {})
        if meta:
            sm = trade_sl_tp.sym_meta(meta)
            item["stop_price_at_min"] = round(trade_sl_tp.price_distance(entry, meta.get("volume_min", 0.01), sm, "stop"), 4)
            item["target_price_at_min"] = round(trade_sl_tp.price_distance(entry, meta.get("volume_min", 0.01), sm, "target"), 4)
        rows.append(item)

    return {
        "ok": True,
        "today": daily_risk.today_str(),
        "updated_at": cfg.get("updated_at", ""),
        "strategies": rows,
    }


@app.get("/api/exness/risk/trade")
def risk_trade_get() -> dict:
    """读取单笔止损止盈配置与当前持仓触发线。"""
    try:
        return _build_trade_risk_view()
    except Exception as e:
        _raise(e, 502, "读取单笔止损止盈状态失败")


@app.post("/api/exness/risk/trade")
def risk_trade_save(payload: dict = Body(...)) -> dict:
    """保存单笔止损止盈配置，策略下一轮自动读取。"""
    strategies = payload.get("strategies")
    if not isinstance(strategies, dict) or not strategies:
        raise HTTPException(status_code=422, detail="strategies 必须是非空对象")

    cleaned: dict[str, dict] = {}
    for name, patch in strategies.items():
        if not isinstance(patch, dict):
            raise HTTPException(status_code=422, detail=f"{name} 配置格式错误")
        item: dict = {}
        if "enabled" in patch:
            item["enabled"] = bool(patch["enabled"])
        if "server_sl_tp" in patch:
            item["server_sl_tp"] = bool(patch["server_sl_tp"])
        if "mode" in patch:
            mode = str(patch["mode"]).lower().strip()
            if mode not in trade_sl_tp.VALID_MODES:
                raise HTTPException(status_code=422, detail=f"{name} 口径仅支持 usd / price")
            item["mode"] = mode
        for key in ("stop", "target"):
            if key in patch:
                try:
                    item[key] = max(0.0, float(patch[key]))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail=f"{name}.{key} 必须是数字")
        cleaned[str(name)] = item

    try:
        trade_sl_tp.save_config(cleaned)
        return _build_trade_risk_view()
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存单笔止损止盈配置失败")


# ══════════════════════════════════════════════════════════════════════════
# 手数模式（自动计算 / 自定义手数）
# 配置落盘 runtime/lot_size.json，策略每轮读取，保存后下一轮即生效

@app.get("/api/exness/lot")
def lot_get() -> dict:
    """读取各策略的手数模式（按策略独立配置）。"""
    try:
        cfg = lot_size.load_config(force=True)
        risk_pct = 0.0
        symbol = "XAUUSDm"
        try:
            raw = json.loads((Path(ROOT_DIR) / "setting.json").read_text(encoding="utf-8"))
            fun = raw.get("EXNESS_FUN", {})
            risk_pct = float(fun.get("risk_pct", 0) or 0)
            symbol = str(fun.get("symbol") or symbol)
        except Exception:
            pass
        try:
            meta = exn.symbol_meta(symbol) or {}
        except Exception:
            meta = {}

        # 每 1 手、价格变动 1.00 对应的账户货币价值（XAUUSDm：1 手 = 100 USD）
        vpu = None
        try:
            tv = float(meta.get("trade_tick_value") or 0)
            ts = float(meta.get("trade_tick_size") or 0)
            if tv > 0 and ts > 0:
                vpu = round(tv / ts, 4)
        except Exception:
            vpu = None

        rows = []
        for name, spec in lot_size.STRATEGY_SPEC.items():
            entry = cfg["strategies"].get(name, {})
            # 单笔止损金额（仅 usd 口径能直接换算成价差）
            stop_usd = None
            try:
                tr = trade_sl_tp.get_entry(name) or {}
                if tr.get("enabled") and str(tr.get("mode", "usd")).lower() == "usd":
                    stop_usd = float(tr.get("stop") or 0) or None
            except Exception:
                stop_usd = None
            rows.append({
                "name": name,
                "label": spec.get("label", name),
                "mode": entry.get("mode", "fixed"),
                # 自动计算时不对前端暴露固定手数，输入框留空，避免误以为它还在生效
                "fixed_lot": entry.get("fixed_lot", 0.01) if entry.get("mode") == "fixed" else None,
                "supports_auto": bool(spec.get("supports_auto")),
                "stop_usd": stop_usd,
            })

        return {
            "ok": True,
            "strategies": rows,
            "updated_at": cfg.get("updated_at", ""),
            "risk_pct": risk_pct,
            "symbol": symbol,
            "volume_min": meta.get("volume_min"),
            "volume_step": meta.get("volume_step"),
            "value_per_price_unit": vpu,
        }
    except Exception as e:
        _raise(e, 502, "读取手数设置失败")


@app.post("/api/exness/lot")
def lot_save(payload: dict = Body(...)) -> dict:
    """按策略保存手数模式：mode=auto 由策略计算，mode=fixed 用 fixed_lot。"""
    strategies = payload.get("strategies")
    if not isinstance(strategies, dict) or not strategies:
        raise HTTPException(status_code=422, detail="strategies 必须是非空对象")

    cleaned: dict[str, dict] = {}
    for name, patch in strategies.items():
        if name not in lot_size.STRATEGY_SPEC:
            raise HTTPException(status_code=422, detail=f"未知策略 {name}")
        if not isinstance(patch, dict):
            raise HTTPException(status_code=422, detail=f"{name} 配置格式错误")

        item: dict = {}
        if "mode" in patch:
            mode = str(patch["mode"]).lower().strip()
            if mode not in lot_size.VALID_MODES:
                raise HTTPException(status_code=422, detail=f"{name}.mode 仅支持 auto / fixed")
            if mode == "auto" and not lot_size.STRATEGY_SPEC[name].get("supports_auto"):
                raise HTTPException(status_code=422, detail=f"{name} 不支持自动计算手数")
            item["mode"] = mode
        if "fixed_lot" in patch:
            try:
                lot = float(patch["fixed_lot"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{name}.fixed_lot 必须是数字")
            if lot <= 0:
                raise HTTPException(status_code=422, detail=f"{name}.fixed_lot 必须大于 0")
            if lot > 100:
                raise HTTPException(status_code=422, detail=f"{name}.fixed_lot 过大（上限 100 手）")
            item["fixed_lot"] = lot
        cleaned[name] = item

    try:
        lot_size.save_config(cleaned)
        return lot_get()
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存手数设置失败")


@app.on_event("startup")
def on_startup() -> None:
    """启动时的初始化。

    EXNESS.auto_login 默认为 False：后端启动不再主动连 MT5，避免用户只选
    Binance 时也把 terminal64.exe 拉起来。只有显式开启才自动登录。
    用户在前端选择 Exness 并登录时，走 /api/auth/exness/login 按需连接。
    """
    cfg = exn.cfg or {}
    if not cfg.get("auto_login", False):
        logger.info("EXNESS.auto_login 未开启，跳过启动自动登录（等待前端选择平台）")
        return
    login = str(cfg.get("login") or "").strip()
    password = str(cfg.get("password") or "").strip()
    server = str(cfg.get("server") or "").strip()
    if not (login and password and server):
        logger.info("EXNESS 未配置账号密码，跳过自动登录")
        return
    try:
        exn.apply_runtime_login(login=login, password=password, server=server)
        AUTH_STATE["exness"] = {"logged_in": True, "username": login, "server": server}
        logger.info("Exness 自动登录成功: login=%s server=%s", login, server)
    except Exception as e:
        logger.warning("Exness 自动登录失败: %s", e)


@app.on_event("shutdown")
def on_shutdown() -> None:
    # 尽量优雅停止子策略
    for n in list(strategy_mgr._defs):
        try:
            strategy_mgr.stop(n)
        except Exception:
            pass
    exn.shutdown()
    logger.info("MT5 已断开")
