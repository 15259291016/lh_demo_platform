"""Exness 策略日志轮转：把超过阈值的日志压缩归档后截断，只保留尾部若干行。

背景：2026-12-22 gold_score_gate.log 涨到 909 MB（触发单日止损后每轮询一次就
刷一条「今日停止交易」），btc_trade_guard.log 也有 40 MB，logs/exness 合计 920 MB。
本脚本可在策略运行中安全执行：先压缩备份，再截断，进程继续以 append 写入即可。

用法：
    python tools/log_rotate.py                 # 默认 >20MB 的 *.log，保留尾部 5000 行
    python tools/log_rotate.py --threshold-mb 50 --keep-lines 2000
    python tools/log_rotate.py --no-backup     # 不压缩备份，直接截断（磁盘紧张时用）
    python tools/log_rotate.py --dry-run       # 只报告不改动
"""
import argparse
import gzip
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs" / "exness"
ARCHIVE_DIR = LOG_DIR / "archive"


def tail_lines(path: Path, keep: int) -> list[str]:
    """从文件尾部读取 keep 行（按块倒序读，避免整文件载入内存）。"""
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        block = 65536
        data = b""
        pos = size
        while pos > 0 and data.count(b"\n") <= keep:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    return [ln.decode("utf-8", "replace") for ln in lines[-keep:]]


def gzip_backup(path: Path, stamp: str) -> Path:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    dst = ARCHIVE_DIR / f"{path.stem}.{stamp}.log.gz"
    with open(path, "rb") as src, gzip.open(dst, "wb", compresslevel=6) as out:
        shutil.copyfileobj(src, out, length=1024 * 1024)
    return dst


def is_running(path: Path) -> bool:
    """该日志对应的策略进程是否仍在写（用进程命令行里的脚本名匹配）。"""
    try:
        import psutil
    except ImportError:
        return False
    script = f"{path.stem}.py".lower()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if (proc.info.get("name") or "").lower() not in ("python.exe", "python", "pythonw.exe"):
                continue
            cl = " ".join(proc.info.get("cmdline") or []).lower()
            if script in cl:
                return True
        except Exception:
            continue
    return False


def rotate(path: Path, keep: int, threshold_mb: float, backup: bool, dry_run: bool) -> None:
    size_mb = path.stat().st_size / 1024 / 1024
    if size_mb < threshold_mb:
        return
    running = is_running(path)
    print(f"[处理] {path.name}  {size_mb:.1f} MB  进程运行中={running}", flush=True)
    if dry_run:
        return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if backup:
        t0 = time.time()
        dst = gzip_backup(path, stamp)
        print(f"  备份 → {dst.relative_to(ROOT)}  "
              f"{dst.stat().st_size / 1024 / 1024:.1f} MB  用时 {time.time() - t0:.0f}s", flush=True)

    if running:
        # 进程仍持有写句柄：截断后它的文件指针停在旧偏移，新内容会写进零填充
        # 空洞（实测 8 秒内文件又涨回 38 MB、99% 为零字节）。因此运行中只备份，
        # 截断留到策略停止后再执行。
        print("  进程运行中：只备份不截断（避免日志被写成零填充空洞）", flush=True)
        return

    keep_tail = tail_lines(path, keep)
    header = (f"===== 日志已轮转 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
              f"（原 {size_mb:.1f} MB，保留尾部 {len(keep_tail)} 行）=====\n")
    with open(path, "r+b") as f:
        f.seek(0)
        f.truncate(0)
        f.write(header.encode("utf-8"))
        for ln in keep_tail:
            f.write((ln + "\n").encode("utf-8"))
    print(f"  截断 → {path.stat().st_size / 1024 / 1024:.2f} MB", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold-mb", type=float, default=20.0)
    ap.add_argument("--keep-lines", type=int, default=5000)
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not LOG_DIR.exists():
        print(f"日志目录不存在: {LOG_DIR}")
        return 1
    total_before = sum(p.stat().st_size for p in LOG_DIR.glob("*.log")) / 1024 / 1024
    for path in sorted(LOG_DIR.glob("*.log")):
        rotate(path, args.keep_lines, args.threshold_mb,
               backup=not args.no_backup, dry_run=args.dry_run)
    total_after = sum(p.stat().st_size for p in LOG_DIR.glob("*.log")) / 1024 / 1024
    print(f"logs/exness: {total_before:.1f} MB → {total_after:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
