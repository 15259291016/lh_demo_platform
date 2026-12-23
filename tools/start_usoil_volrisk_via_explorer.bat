@echo off
chcp 65001 >nul
rem ─────────────────────────────────────────────────────────────
rem  单策略拉起（explorer 跳板）：只起 usoil_volrisk，不动后端/前端/其它策略。
rem  必须由 explorer.exe 拉起，否则进程会随对话工具会话结束被回收。
rem  用法：explorer.exe "<本文件绝对路径>"
rem  关键：PYTHONIOENCODING=utf-8 必须设（否则横幅里的 R² 会按 GBK 打死进程）。
rem ─────────────────────────────────────────────────────────────
set "ROOT=E:\code\python\lh_demo_platform"
set "PY=D:\Miniconda3\envs\lh-demo-0.1\python.exe"
if not exist "%PY%" set "PY=python"

set PYTHONUNBUFFERED=1
set PYTHONIOENCODING=utf-8
rem 账号不写死在这里：策略会从 setting.json 读取（该文件已被 .gitignore 排除）。
set EXNESS_EXPECTED_SERVER=Exness-MT5Trial5
set EXNESS_ACCOUNT_MODE=demo

cd /d "%ROOT%\strategies\exness\usoil_volrisk"
"%PY%" -u "%ROOT%\strategies\exness\usoil_volrisk\usoil_volrisk.py" --setting "%ROOT%\setting.json" >> "%ROOT%\logs\exness\usoil_volrisk.log" 2>> "%ROOT%\logs\exness\usoil_volrisk.err"
