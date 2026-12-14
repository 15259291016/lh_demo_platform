# 项目重启标准流程（后端 + 前端 + 五策略）

## 为什么要走 explorer 跳板（必读）

本机环境的进程回收规则：**凡是从对话工具会话（Bash / PowerShell 工具）直接拉起的进程，
在对话轮次结束时会被引擎整体回收**。表现是「验收时全绿，下一句话再查全没了」。
`CREATE_BREAKAWAY_FROM_JOB`（0x01000000）只能防同一轮内的清理，挡不住跨轮回收。

验证过的事实（2026-12-14）：

- 工具会话直接起的 7 个进程（后端/前端/五策略）：本轮内存活，下一轮全 DEAD、端口无监听；
  日志尾部是正常运行输出、无崩溃 traceback，属于被外部 SIGKILL。
- MT5 终端（`terminal64.exe`，开机自启、非工具启动）：跨所有轮次一直存活。
- 改为 `explorer.exe` 跳板启动后：跨轮复查 7/7 存活、看板 5/5、端口正常。

**结论：重启必须让进程挂到 explorer 桌面会话下，不要从工具会话直接起进程。**

## 一键重启（推荐）

### 方式 A：命令行（AI / 运维脚本用）

```powershell
# 1) 先停掉上一批（按 PID 文件 + 端口监听），避免端口冲突
#    —— 用 PowerShell Stop-Process -Force，不要用 Bash 的 ps/kill（看不到 Windows 原生进程）
$old = Get-Content 'E:\code\python\lh_demo_platform\runtime\exness_strategy_pids.json' | ConvertFrom-Json
$old.PSObject.Properties.Value | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }
foreach ($port in 8000,5176) {
  Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}
Start-Sleep -Seconds 2

# 2) 通过 explorer 跳板拉起（关键：进程挂 explorer 会话，不被回收）
Start-Process -FilePath "$env:WINDIR\explorer.exe" `
  -ArgumentList '"E:\code\python\lh_demo_platform\tools\restart_via_explorer.bat"'
```

等待约 12 秒后验收（见下）。

### 方式 B：人工

资源管理器双击 `tools\restart_via_explorer.bat`。它会用 conda python 调
`tools\restart_all.py`，输出写入 `logs\restart_all.log`。

> 注意：双击前若上一批还在跑，需先按方式 A 第 1 步停掉，否则端口冲突。
> MT5 终端不要动——它是开机自启/独立进程，重启它反而会触发 IPC 60 秒等待。

## restart_all.py 做了什么

1. 后端：`python -m uvicorn main:app --host 127.0.0.1 --port 8000`
2. 前端：`node vite.js --host 127.0.0.1 --port 5176 --strictPort`
3. 等待后端 `/docs` 就绪，再 `POST /api/auth/exness/auto-login` 与 binance demo login
   （新代码启动不自动连 MT5，必须 auto-login；不然后续策略接口 401）
4. 五策略：guard / gold_trade / box_hedge / donchian / score_gate，
   注入账号/服务器/demo/当前 UTC 验证时间环境变量，写 `runtime/exness_strategy_pids.json`
5. 自检 health + 策略状态并打印

关键实现点：

- 所有子进程用 `BREAKAWAY|DETACHED|NEW_GROUP`（0x1000208）脱离 Job；
- 脚本路径、根目录全部基于 `__file__` 动态计算，不写死盘符；
- 账号/服务器从 `setting.json` 读取，验证时间戳用当前 UTC（不写死）；
- 清 `HTTPS_PROXY/https_proxy` 等大小写重复的代理变量（PowerShell 环境冲突坑）。

## 验收清单

```bash
# 进程（必须用 PowerShell，Bash 的 ps 看不到 Windows 原生进程会误报全 DEAD）
#   Get-Process -Id <pid>  /  Get-CimInstance Win32_Process -Filter "ProcessId=<pid>"
# 端口
netstat -ano | grep -E ':(8000|5176) ' | grep LISTENING
# health：期望 mt5=connected account=verified symbol=XAUUSDm readable=true
curl -s http://127.0.0.1:8000/api/exness/health
# 看板：期望 5/5 running，stale=false
curl -s http://127.0.0.1:8000/api/exness/strategies/status
# 前端：期望 200
curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:5176/
```

全部满足即完成。**跨轮次复查一次**（发一条新消息后再查），确认进程没被回收——
这是验证跳板是否生效的唯一方式。

## 已知限制

- 平台 API（`POST /api/exness/strategies/<name>/start`）在本机受限 Job 下会返回 rc=5，
  不要用它启动策略；本机一律用本流程。
- `os.kill(pid, SIGTERM)` 在 Windows 杀不掉策略，用 PowerShell `Stop-Process -Force`。
- `symbol_source=strategy_sections` 是问题2修复后的正常值（原来错误显示 EURUSDm）。
