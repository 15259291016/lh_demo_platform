@echo off
chcp 65001 >nul
rem ─────────────────────────────────────────────────────────────
rem  explorer 跳板：本批处理由 explorer.exe 拉起，因此整条进程链
rem  挂在桌面会话（explorer）下，不会随对话工具会话结束被回收。
rem  用法：资源管理器双击本文件，或：
rem    explorer.exe "<本文件绝对路径>"
rem  详见 docs/EXNESS_RESTART_PROCEDURE.md
rem ─────────────────────────────────────────────────────────────
set "ROOT=%~dp0.."
set "PY=D:\Miniconda3\envs\lh-demo-0.1\python.exe"
if not exist "%PY%" set "PY=C:\Users\Administrator\.conda\envs\lh-demo-0.1\python.exe"
if not exist "%PY%" set "PY=python"
cd /d "%ROOT%"
"%PY%" "%ROOT%\tools\restart_all.py" > "%ROOT%\logs\restart_all.log" 2>&1
