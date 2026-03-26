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

echo ===============================
echo 量化交易看板 启动脚本
echo ===============================
echo.
echo [提示] 如需使用 Exness MT5 功能，请确保:
echo   1. MetaTrader 5 客户端已安装并运行
echo   2. setting.json 中 EXNESS 配置已填写
echo   3. conda 环境已安装 MetaTrader5 和 pandas
echo.

echo [1/2] 启动后端服务窗口...
start "Quant Backend" /D "%ROOT_DIR%backend" cmd /k "call %CONDA_ACTIVATE% bnlh && pip install -r requirements.txt && uvicorn main:app --reload --host 0.0.0.0 --port 8000"

echo [2/2] 启动前端服务窗口...
start "Quant Frontend" /D "%ROOT_DIR%frontend" cmd /k "if not exist node_modules npm install && npm run dev"

echo.
echo 已启动：
echo   后端: http://127.0.0.1:8000
echo   前端: http://127.0.0.1:5176
echo.
echo 按任意键关闭本窗口（服务仍在新窗口运行）...
pause >nul
