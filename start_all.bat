@echo off
setlocal

set "ROOT_DIR=%~dp0"
set "CONDA_ACTIVATE=D:\ProgramData\miniconda3\Scripts\activate.bat"

if not exist "%CONDA_ACTIVATE%" (
  echo [错误] 未找到 conda 激活脚本: %CONDA_ACTIVATE%
  echo 请修改 start_all.bat 中的 CONDA_ACTIVATE 路径
  pause
  exit /b 1
)

echo [1/2] 启动后端服务窗口...
start "Binance Backend" /D "%ROOT_DIR%backend" cmd /k "call %CONDA_ACTIVATE% bnlh && pip install -r requirements.txt && uvicorn main:app --reload --host 0.0.0.0 --port 8000"

echo [2/2] 启动前端服务窗口...
start "Binance Frontend" /D "%ROOT_DIR%frontend" cmd /k "if not exist node_modules npm install && npm run dev"

echo 已启动：
echo - 后端: http://127.0.0.1:8000
echo - 前端: http://127.0.0.1:5176
echo.
echo 按任意键关闭本窗口（服务仍在新窗口运行）...
pause >nul

