"""带大小上限的日志管道：子进程 stdout/stderr → 管道 → 本进程轮转写入。

为什么需要它
------------
`restart_all.py` 原本用 ``open(log, "a")`` 打开日志并把句柄交给子进程，父进程
关闭自己的副本后，子进程仍持有该文件的 OS 句柄。此时外部截断文件是**不安全**的：

    append 标志只存在于父进程的 CRT fd 表中，子进程继承到的 OS 句柄只保留了
    文件指针。截断后子进程仍往旧偏移写入，于是文件里出现零填充空洞
    （实测：截断 6148 字节的日志后，24.09% 字节为 0，恰好等于截断前的体积）。

`tools/log_rotate.py` 因此对运行中的进程「只备份不截断」，日志实际永远清不掉。

本脚本把链路改成：子进程 → 匿名管道 → 本进程独占日志文件。日志句柄只由本进程
持有，轮转（改名 + 压缩 + 新建）随时安全，子进程完全无感，不需要重启策略。

用法（一般由 restart_all.py 自动拉起，无需手动执行）：
    python -u tools/log_pump.py --log logs/exness/gold_trade.log
    python -u tools/log_pump.py --log X.log --max-mb 64 --keep 3 --no-gzip

设计要点
--------
- 读线程只负责把 stdin 搬进队列，写线程负责落盘与轮转；压缩放到独立守护线程，
  轮转瞬间不会阻塞子进程（队列提供背压，最坏情况是子进程短暂阻塞，而不是丢日志）。
- 写入异常（磁盘满等）一律吞掉并继续排水：**本进程绝不能退出**，否则子进程下次
  print 会拿到 BrokenPipeError 而崩溃。
- 全部按二进制处理，不做编解码，避免策略输出里的非法字节搞垮管道。
"""
import argparse
import gzip
import os
import queue
import shutil
import sys
import threading
from datetime import datetime
from pathlib import Path

CHUNK = 65536
QUEUE_MAX = 512  # 约 32 MB 缓冲，超出则对子进程形成背压


def _gzip_and_prune(src: Path, stem: str, archive_dir: Path, keep: int, do_gzip: bool) -> None:
    """把轮转下来的文件压缩归档，并清理超出 keep 数量的旧归档。"""
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
        if do_gzip:
            dst = archive_dir / (src.name[: -len(".rotating")] + ".gz")
            with open(src, "rb") as f, gzip.open(dst, "wb", compresslevel=6) as out:
                shutil.copyfileobj(f, out, length=1024 * 1024)
            src.unlink(missing_ok=True)
        else:
            src.rename(archive_dir / src.name[: -len(".rotating")])

        olds = sorted(archive_dir.glob(f"{stem}.*.log.gz") if do_gzip
                      else archive_dir.glob(f"{stem}.*.log"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        for p in olds[keep:]:
            try:
                p.unlink()
            except Exception:
                # 裁剪只影响磁盘占用，不影响日志完整性：删除失败（如被安全删除
                # 钩子拦截）时静默跳过，下一轮轮转会再试，避免刷 stderr。
                pass
    except Exception:
        # 归档失败不影响主链路：原文件留在原地，下一轮再试
        pass


class RotatingWriter:
    def __init__(self, log_path: Path, max_bytes: int, keep: int,
                 archive_dir: Path, do_gzip: bool) -> None:
        self.log_path = log_path
        self.max_bytes = max_bytes
        self.keep = keep
        self.archive_dir = archive_dir
        self.do_gzip = do_gzip
        # 轮转产生的压缩线程必须被跟踪：进程退出前要 join，否则 daemon 线程会被
        # 直接杀掉，导致归档被截断、已轮转的日志丢失（实测 6000 行只剩 556 行）。
        self._rotators: list[threading.Thread] = []
        # 归档名必须全局唯一：只用「秒」精度时，同一秒内发生多次轮转会让 os.replace
        # 覆盖掉上一个归档，实测 20000 行只剩 9129 行。用「毫秒 + 递增序号」杜绝撞名。
        self._seq = 0
        self._open()

    def _open(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.log_path, "ab")
        self.size = self.log_path.stat().st_size if self.log_path.exists() else 0

    def write(self, data: bytes) -> None:
        self.f.write(data)
        # 必须每块 flush：open(...,"ab") 是带 8KB 缓冲的 BufferedWriter，不 flush 时
        # 小日志（如策略处于日风控锁定期只偶尔打印一行）会一直滞留内存，磁盘上日志
        # 文件长期 0 字节 → 看板按 mtime 判定 stale=True（实测 2026-12-31 重启后
        # 4 个主策略日志 0 字节被判卡住；短时间测试因进程退出才 flush 掩盖了问题）。
        self.f.flush()
        self.size += len(data)
        if self.size >= self.max_bytes:
            self._rotate()

    def _rotate(self) -> None:
        try:
            self.f.close()
        except Exception:
            pass
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:19]  # 含毫秒
        self._seq += 1
        # {stem}.{stamp}-{seq}.log.rotating —— 与归档目录里的 *.log.gz 互不冲突
        rotating = self.log_path.parent / f"{self.log_path.stem}.{stamp}-{self._seq}.log.rotating"
        try:
            os.replace(self.log_path, rotating)
        except Exception:
            # 改名失败（被占用等）：重新打开原文件继续写，宁可超限也不丢日志
            self._open()
            return

        self._open()
        try:
            self.f.write(
                ("===== 日志已轮转 %s（上限 %.0f MB，归档见 %s）=====\n"
                 % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    self.max_bytes / 1048576, self.archive_dir.name)).encode("utf-8")
            )
            self.size = self.f.tell()
        except Exception:
            pass

        t = threading.Thread(
            target=_gzip_and_prune,
            args=(rotating, self.log_path.stem, self.archive_dir, self.keep, self.do_gzip),
            daemon=True,
        )
        t.start()
        self._rotators = [x for x in self._rotators if x.is_alive()] + [t]  # 回收已结束的

    def run(self, q: "queue.Queue[bytes | None]") -> None:
        while True:
            data = q.get()
            if data is None:
                break
            try:
                self.write(data)
            except Exception:
                # 磁盘满 / 句柄失效：尝试重开一次，失败也继续排水，绝不退出
                try:
                    self._open()
                except Exception:
                    pass

    def close(self) -> None:
        try:
            self.f.flush()
            self.f.close()
        except Exception:
            pass
        # 等所有压缩线程收尾，否则进程退出时它们会被强杀、归档残缺
        for t in self._rotators:
            try:
                t.join(timeout=120)
            except Exception:
                pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True, help="目标日志文件路径")
    ap.add_argument("--max-mb", type=float, default=64.0, help="单文件大小上限（MB）")
    ap.add_argument("--keep", type=int, default=3, help="保留的归档份数")
    ap.add_argument("--archive-dir", default=None, help="归档目录，默认 <log所在目录>/archive")
    ap.add_argument("--no-gzip", action="store_true", help="只改名不压缩（磁盘紧张时用）")
    args = ap.parse_args()

    log_path = Path(args.log).resolve()
    archive_dir = Path(args.archive_dir).resolve() if args.archive_dir \
        else log_path.parent / "archive"

    q: "queue.Queue[bytes | None]" = queue.Queue(maxsize=QUEUE_MAX)
    writer = RotatingWriter(log_path, int(args.max_mb * 1048576), args.keep,
                            archive_dir, not args.no_gzip)
    t = threading.Thread(target=writer.run, args=(q,), daemon=True)
    t.start()

    stdin = sys.stdin.buffer
    try:
        while True:
            # read1：有数据就返回，不等凑满 CHUNK，避免行日志延迟
            data = stdin.read1(CHUNK) if hasattr(stdin, "read1") else stdin.read(CHUNK)
            if not data:
                break
            q.put(data)
    except Exception:
        pass
    finally:
        q.put(None)
        t.join(timeout=30)
        writer.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
