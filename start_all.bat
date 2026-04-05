@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul

echo ╔══════════════════════════════════════════════╗
echo ║        量化交易看板  一键启动 v3             ║
echo ║  Binance (加密货币)  +  Exness MT5 (外汇)   ║
echo ╚══════════════════════════════════════════════╝
echo.

set "ROOT_DIR=%~dp0"
set "NODE_VERSION=20"
set "PYTHON_VERSION=3.11"
set "CONDA_ENV=lh-demo-0.1"
set "BACKEND_PORT=8000"
set "FRONTEND_PORT=5176"

rem ══════════════════════════════════════════════
rem  1. 检查 nvm
rem ══════════════════════════════════════════════
echo [1/6] 检查 nvm...
nvm version >nul 2>&1
if errorlevel 1 (
  echo [错误] 未找到 nvm，请先安装 nvm-windows
  echo        下载地址: https://github.com/coreybutler/nvm-windows/releases
  pause
  exit /b 1
)
for /f "tokens=*" %%v in ('nvm version 2^>nul') do set "NVM_VER=%%v"
echo [OK] nvm !NVM_VER!

rem ══════════════════════════════════════════════
rem  2. 检查 conda
rem ══════════════════════════════════════════════
echo [2/6] 检查 conda...
conda --version >nul 2>&1
if errorlevel 1 (
  echo [错误] 未找到 conda，请先安装 Miniconda 或 Anaconda
  echo        下载地址: https://docs.conda.io/en/latest/miniconda.html
  pause
  exit /b 1
)
for /f "tokens=*" %%v in ('conda --version 2^>nul') do set "CONDA_VER=%%v"
echo [OK] !CONDA_VER!

rem ══════════════════════════════════════════════
rem  3. 检查并安装 Node.js (nvm)
rem ══════════════════════════════════════════════
echo [3/6] 检查 Node.js %NODE_VERSION% LTS...
nvm list | findstr /C:"%NODE_VERSION%." >nul 2>&1
if errorlevel 1 (
  echo [安装] Node.js %NODE_VERSION% LTS 未找到，正在安装...
  echo        设置 nvm 镜像源为淘宝镜像...
  nvm node_mirror https://npmmirror.com/mirrors/node/
  nvm npm_mirror  https://npmmirror.com/mirrors/npm/
  nvm install %NODE_VERSION%
  if errorlevel 1 (
    echo [错误] Node.js 安装失败
    pause
    exit /b 1
  )
  echo [OK] Node.js %NODE_VERSION% 安装完成
) else (
  echo [跳过] Node.js %NODE_VERSION% 已安装
)

echo        切换到 Node.js %NODE_VERSION%...
nvm use %NODE_VERSION% >nul 2>&1
if errorlevel 1 (
  for /f "tokens=*" %%v in ('nvm list ^| findstr /C:"%NODE_VERSION%."') do (
    set "EXACT_NODE=%%v"
    set "EXACT_NODE=!EXACT_NODE:*  =!"
    set "EXACT_NODE=!EXACT_NODE: =!"
    set "EXACT_NODE=!EXACT_NODE:*=!"
  )
  nvm use !EXACT_NODE! >nul 2>&1
)

for /f "tokens=*" %%v in ('node --version 2^>nul') do set "NODE_VER=%%v"
echo [OK] Node.js !NODE_VER!

npm config set registry https://registry.npmmirror.com >nul 2>&1
echo [OK] npm 镜像已设置为 npmmirror.com

rem ══════════════════════════════════════════════
rem  4. 检查并创建 conda 环境
rem ══════════════════════════════════════════════
echo [4/6] 检查 conda 环境 %CONDA_ENV%...
conda env list | findstr /C:"%CONDA_ENV%" >nul 2>&1
if errorlevel 1 (
  echo [安装] conda 环境 %CONDA_ENV% 未找到，正在创建 Python %PYTHON_VERSION%...
  echo        设置 conda 镜像源为清华镜像...
  conda config --add channels https://mirrors.tuna.tsinghua.edu.cn/anaconda/pkgs/main/ >nul 2>&1
  conda config --add channels https://mirrors.tuna.tsinghua.edu.cn/anaconda/pkgs/free/ >nul 2>&1
  conda config --set show_channel_urls yes >nul 2>&1
  conda create -n %CONDA_ENV% python=%PYTHON_VERSION% -y
  if errorlevel 1 (
    echo [错误] conda 环境创建失败
    pause
    exit /b 1
  )
  echo [OK] conda 环境 %CONDA_ENV% 创建完成
) else (
  echo [跳过] conda 环境 %CONDA_ENV% 已存在
)

call conda run -n %CONDA_ENV% pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>&1
echo [OK] pip 镜像已设置为清华镜像

rem ══════════════════════════════════════════════
rem  5. 安装后端依赖
rem ══════════════════════════════════════════════
echo [5/6] 检查后端 Python 依赖...
rem 同时检查 Binance 与 Exness 关键包，避免误判
set "PY_DEPS_OK=1"
call conda run -n %CONDA_ENV% pip show fastapi >nul 2>&1 || set "PY_DEPS_OK=0"
call conda run -n %CONDA_ENV% pip show MetaTrader5 >nul 2>&1 || set "PY_DEPS_OK=0"
call conda run -n %CONDA_ENV% pip show pandas >nul 2>&1 || set "PY_DEPS_OK=0"

if "%PY_DEPS_OK%"=="0" (
  echo [安装] 安装后端依赖 (requirements.txt)...
  call conda run -n %CONDA_ENV% pip install -r "%ROOT_DIR%backend\requirements.txt"
  if errorlevel 1 (
    echo [错误] 后端依赖安装失败
    pause
    exit /b 1
  )
  echo [OK] 后端依赖安装完成
) else (
  echo [跳过] 后端依赖已安装（fastapi / MetaTrader5 / pandas）
)

rem 5.1 校验 NumPy 版本（MetaTrader5 5.0.45 需 numpy<2）
set "NUMPY_MAJOR="
for /f "tokens=*" %%v in ('conda run -n %CONDA_ENV% python -c "import numpy as n; print(n.__version__.split(\".\")[0])" 2^>nul') do set "NUMPY_MAJOR=%%v"

if not defined NUMPY_MAJOR (
  echo [安装] 未检测到 numpy，正在安装兼容版本 numpy^<2 ...
  call conda run -n %CONDA_ENV% pip install "numpy<2"
  if errorlevel 1 (
    echo [错误] numpy 安装失败
    pause
    exit /b 1
  )
  echo [OK] numpy 已安装为兼容版本
) else (
  if %NUMPY_MAJOR% GEQ 2 (
    echo [修复] 检测到 numpy 主版本为 %NUMPY_MAJOR%，与 MetaTrader5 不兼容，正在降级...
    call conda run -n %CONDA_ENV% pip install "numpy<2"
    if errorlevel 1 (
      echo [错误] numpy 降级失败
      pause
      exit /b 1
    )
    echo [OK] numpy 已降级到 2 以下
  ) else (
    echo [跳过] numpy 版本兼容（主版本: %NUMPY_MAJOR%）
  )
)

rem ══════════════════════════════════════════════
rem  6. 安装前端依赖
rem ══════════════════════════════════════════════
echo [6/6] 检查前端 node_modules...
if not exist "%ROOT_DIR%frontend\node_modules" (
  echo [安装] 安装前端依赖 (npm install)...
  pushd "%ROOT_DIR%frontend"
  npm install
  if errorlevel 1 (
    echo [错误] 前端依赖安装失败
    popd
    pause
    exit /b 1
  )
  popd
  echo [OK] 前端依赖安装完成
) else (
  echo [跳过] node_modules 已存在
)

rem ══════════════════════════════════════════════
rem  启动服务
rem ══════════════════════════════════════════════
echo.
echo ══════════════════════════════════════════════
echo  环境检查完成，正在启动服务...
echo ══════════════════════════════════════════════
echo.

echo [提示] Exness MT5 功能需要 MetaTrader 5 客户端已在本机运行
echo.

echo 启动后端 (conda env: %CONDA_ENV%, port: %BACKEND_PORT%)...
for /f "tokens=*" %%p in ('where conda') do set "CONDA_EXE=%%p"
for %%p in ("%CONDA_EXE%") do set "CONDA_ROOT=%%~dpp"
set "CONDA_ACTIVATE=%CONDA_ROOT%activate.bat"

start "Quant Backend" /D "%ROOT_DIR%backend" cmd /k "call "%CONDA_ACTIVATE%" %CONDA_ENV% ^& uvicorn main:app --reload --host 0.0.0.0 --port %BACKEND_PORT%"

echo 启动前端 (port: %FRONTEND_PORT%)...
start "Quant Frontend" /D "%ROOT_DIR%frontend" cmd /k "npm run dev"

echo 启动黄金快攻策略 (trade_fun.py, DRY_RUN模式)...
start "Gold TradeFun" /D "%ROOT_DIR%" cmd /k "call "%CONDA_ACTIVATE%" %CONDA_ENV% ^& python trade_fun.py --setting setting.json"

echo.
echo ╔══════════════════════════════════════════════╗
echo ║  服务已启动！                                ║
echo ║  后端 API :  http://127.0.0.1:%BACKEND_PORT%           ║
echo ║  API 文档 :  http://127.0.0.1:%BACKEND_PORT%/docs      ║
echo ║  前端看板 :  http://127.0.0.1:%FRONTEND_PORT%           ║
echo ║  黄金策略 :  Gold TradeFun 窗口（DRY模式）  ║
echo ╚══════════════════════════════════════════════╝
echo.
echo 按任意键关闭本窗口（服务仍在新窗口运行）...
pause >nul
