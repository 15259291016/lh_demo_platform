@echo off

setlocal EnableDelayedExpansion

chcp 65001 >nul



echo ==================================================

echo   量化交易看板 - 一键启动 v3

echo   Binance ^(加密货币^) + Exness MT5 ^(外汇^)

echo ==================================================

echo.



set "ROOT_DIR=%~dp0"

set "NODE_VERSION=20"

set "PYTHON_VERSION=3.11"

set "CONDA_ENV=lh-demo-0.1"
set "SKIP_CONDA_CREATE=1"

set "BACKEND_PORT=8000"

set "FRONTEND_PORT=5176"

set "NODE_EXACT_VERSION="

set "NVM_HOME_DIR="

set "NODE_BIN_DIR="

set "NPM_CMD="



rem ==================================================

rem  1. 检查 nvm

rem ==================================================

echo [1/6] 检查 nvm...

set "NVM_CMD="

for /f "delims=" %%p in ('where nvm.exe 2^>nul') do (

  if not defined NVM_CMD set "NVM_CMD=%%p"

)

if not defined NVM_CMD if defined NVM_HOME if exist "%NVM_HOME%\nvm.exe" set "NVM_CMD=%NVM_HOME%\nvm.exe"

if not defined NVM_CMD if exist "%ProgramFiles%\nvm\nvm.exe" set "NVM_CMD=%ProgramFiles%\nvm\nvm.exe"

if not defined NVM_CMD if exist "%ProgramFiles(x86)%\nvm\nvm.exe" set "NVM_CMD=%ProgramFiles(x86)%\nvm\nvm.exe"

if not defined NVM_CMD if exist "%AppData%\nvm\nvm.exe" set "NVM_CMD=%AppData%\nvm\nvm.exe"

if not defined NVM_CMD (

  for /f "tokens=2,*" %%a in ('reg query "HKCU\Environment" /v NVM_HOME 2^>nul ^| findstr /R /C:"NVM_HOME"') do (

    if exist "%%b\nvm.exe" set "NVM_CMD=%%b\nvm.exe"

  )

)

if not defined NVM_CMD (

  for /f "tokens=2,*" %%a in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v NVM_HOME 2^>nul ^| findstr /R /C:"NVM_HOME"') do (

    if exist "%%b\nvm.exe" set "NVM_CMD=%%b\nvm.exe"

  )

)

if defined NVM_CMD call "%NVM_CMD%" version >nul 2>&1

if errorlevel 1 (

  echo [错误] 未找到可用的 nvm.exe

  echo        请确认 nvm-windows 已正确安装，并且 PATH 或 NVM_HOME 已生效

  pause

  exit /b 1

)

for /f "tokens=*" %%v in ('call "%NVM_CMD%" version 2^>nul') do set "NVM_VER=%%v"

for /f "tokens=3,*" %%a in ('call "%NVM_CMD%" root 2^>nul ^| findstr /C:"Current Root:"') do set "NVM_HOME_DIR=%%a %%b"

if not defined NVM_HOME_DIR for %%p in ("%NVM_CMD%") do set "NVM_HOME_DIR=%%~dpp"

echo [OK] nvm !NVM_VER!



rem ==================================================

rem  2. 检查 conda

rem ==================================================

echo [2/6] 检查 conda...

call conda --version >nul 2>&1

if errorlevel 1 (

  echo [错误] 未找到 conda，请先安装 Miniconda 或 Anaconda

  echo        下载地址: https://docs.conda.io/en/latest/miniconda.html

  pause

  exit /b 1

)

for /f "tokens=*" %%v in ('call conda --version 2^>nul') do set "CONDA_VER=%%v"

echo [OK] !CONDA_VER!



rem ==================================================

rem  3. 检查并安装 Node.js (nvm)

rem ==================================================

echo [3/6] 检查 Node.js %NODE_VERSION% LTS...

call "%NVM_CMD%" list | findstr /C:"%NODE_VERSION%." >nul 2>&1

if errorlevel 1 (

  echo [安装] Node.js %NODE_VERSION% LTS 未找到，正在安装...

  echo        设置 nvm 镜像源为淘宝镜像...

  call "%NVM_CMD%" node_mirror https://npmmirror.com/mirrors/node/

  call "%NVM_CMD%" npm_mirror https://npmmirror.com/mirrors/npm/

  call "%NVM_CMD%" install %NODE_VERSION%

  if errorlevel 1 (

    echo [错误] Node.js 安装失败

    pause

    exit /b 1

  )

  echo [OK] Node.js %NODE_VERSION% 安装完成

) else (

  echo [跳过] Node.js %NODE_VERSION% 已安装

)



set "NODE_EXACT_VERSION="
for /f "tokens=*" %%v in ('call "%NVM_CMD%" current 2^>nul') do set "NODE_EXACT_VERSION=%%v"
if defined NODE_EXACT_VERSION set "NODE_EXACT_VERSION=!NODE_EXACT_VERSION: =!"
if /i "!NODE_EXACT_VERSION!"=="none" set "NODE_EXACT_VERSION="

if not defined NODE_EXACT_VERSION (

  echo [错误] 未找到 Node.js %NODE_VERSION% 对应的精确版本号

  pause

  exit /b 1

)



echo        切换到 Node.js !NODE_EXACT_VERSION!...

call "%NVM_CMD%" use !NODE_EXACT_VERSION! >nul 2>&1

if errorlevel 1 (

  call "%NVM_CMD%" use !NODE_EXACT_VERSION! >nul 2>&1

)

for /f "tokens=*" %%v in ('node --version 2^>nul') do set "NODE_VER=%%v"

echo [OK] Node.js !NODE_VER!



set "NODE_BIN_DIR="

if defined NVM_HOME_DIR if exist "!NVM_HOME_DIR!\!NODE_EXACT_VERSION!\npm.cmd" set "NODE_BIN_DIR=!NVM_HOME_DIR!\!NODE_EXACT_VERSION!\"

if not defined NODE_BIN_DIR if defined NVM_HOME_DIR if exist "!NVM_HOME_DIR!\v!NODE_EXACT_VERSION!\npm.cmd" set "NODE_BIN_DIR=!NVM_HOME_DIR!\v!NODE_EXACT_VERSION!\"

if not defined NODE_BIN_DIR (

  for /f "tokens=*" %%v in ('where npm.cmd 2^>nul') do (

    if not defined NODE_BIN_DIR set "NODE_BIN_DIR=%%~dpv"

  )

)

if not defined NODE_BIN_DIR (

  echo [错误] 未能定位 npm.cmd，请检查 nvm 安装的 Node.js 是否完整

  pause

  exit /b 1

)

set "PATH=!NODE_BIN_DIR!;%PATH%"

if defined NVM_HOME_DIR set "PATH=!NVM_HOME_DIR!;%PATH%"

set "NPM_CMD=!NODE_BIN_DIR!npm.cmd"

call !NPM_CMD! config set registry https://registry.npmmirror.com >nul 2>&1

echo [OK] npm 镜像已设置为 npmmirror.com



rem ==================================================

rem  4. 检查并创建 conda 环境

rem ==================================================

echo [4/6] 检查 conda 环境 %CONDA_ENV%...

if "%SKIP_CONDA_CREATE%"=="1" (

  echo [跳过] 已设置 SKIP_CONDA_CREATE=1，跳过 conda 环境创建
  call conda env list | findstr /C:"%CONDA_ENV%" >nul 2>&1
  if errorlevel 1 (
    echo [提示] 目标环境 %CONDA_ENV% 不存在，自动回退到 base
    set "CONDA_ENV=base"
  ) else (
    echo [OK] 检测到 conda 环境 %CONDA_ENV%
  )

) else (

  call conda env list | findstr /C:"%CONDA_ENV%" >nul 2>&1

  if errorlevel 1 (

    echo [安装] conda 环境 %CONDA_ENV% 未找到，正在创建 Python %PYTHON_VERSION%...

    echo        优先使用 defaults 通道创建环境...
    call conda create -n %CONDA_ENV% python=%PYTHON_VERSION% -y --override-channels -c defaults

    if errorlevel 1 (

      echo [警告] defaults 创建失败，尝试 conda-forge...
      call conda create -n %CONDA_ENV% python=%PYTHON_VERSION% -y --override-channels -c conda-forge

    )

    if errorlevel 1 (

      echo [警告] conda 环境创建失败，自动回退到 base 环境继续启动

      set "CONDA_ENV=base"

    )

    echo [OK] conda 环境 %CONDA_ENV% 创建完成

  ) else (

    echo [跳过] conda 环境 %CONDA_ENV% 已存在

  )

)



call conda run -n %CONDA_ENV% pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>&1

echo [OK] pip 镜像已设置为清华镜像



rem ==================================================

rem  5. 安装后端依赖

rem ==================================================

echo [5/6] 检查后端 Python 依赖...

set "PY_DEPS_OK=1"

call conda run -n %CONDA_ENV% pip show fastapi >nul 2>&1 || set "PY_DEPS_OK=0"

call conda run -n %CONDA_ENV% pip show MetaTrader5 >nul 2>&1 || set "PY_DEPS_OK=0"

call conda run -n %CONDA_ENV% pip show pandas >nul 2>&1 || set "PY_DEPS_OK=0"
call conda run -n %CONDA_ENV% pip show psutil >nul 2>&1 || set "PY_DEPS_OK=0"

if "%PY_DEPS_OK%"=="0" goto STEP5_INSTALL_DEPS

echo [跳过] 后端依赖已安装: fastapi / MetaTrader5 / pandas

goto STEP5_NUMPY_CHECK



:STEP5_INSTALL_DEPS

echo [安装] 安装后端依赖 ^(requirements.txt^)...

call conda run -n %CONDA_ENV% pip install -r "%ROOT_DIR%backend\requirements.txt"

if errorlevel 1 (

  echo [错误] 后端依赖安装失败

  pause

  exit /b 1

)

echo [OK] 后端依赖安装完成



:STEP5_NUMPY_CHECK

rem 5.1 校验 NumPy 版本（MetaTrader5 5.0.45 需 numpy<2）

set "NUMPY_VER="

set "NUMPY_MAJOR="

for /f "tokens=2" %%v in ('call conda run -n %CONDA_ENV% pip show numpy 2^>nul ^| findstr /B /C:"Version:"') do set "NUMPY_VER=%%v"

for /f "tokens=1 delims=." %%v in ("!NUMPY_VER!") do set "NUMPY_MAJOR=%%v"

if not defined NUMPY_MAJOR goto STEP5_INSTALL_NUMPY

if !NUMPY_MAJOR! GEQ 2 goto STEP5_DOWNGRADE_NUMPY

echo [跳过] numpy 版本兼容，主版本: !NUMPY_MAJOR!

goto STEP6_FRONTEND



:STEP5_INSTALL_NUMPY

echo [安装] 未检测到 numpy，正在安装兼容版本 numpy^<2 ...

call conda run -n %CONDA_ENV% pip install "numpy<2"

if errorlevel 1 (

  echo [错误] numpy 安装失败

  pause

  exit /b 1

)

echo [OK] numpy 已安装为兼容版本

goto STEP6_FRONTEND



:STEP5_DOWNGRADE_NUMPY

echo [修复] 检测到 numpy 主版本为 !NUMPY_MAJOR!，与 MetaTrader5 不兼容，正在降级...

call conda run -n %CONDA_ENV% pip install "numpy<2"

if errorlevel 1 (

  echo [错误] numpy 降级失败

  pause

  exit /b 1

)

echo [OK] numpy 已降级到 2 以下



:STEP6_FRONTEND

rem ==================================================

rem  6. 安装前端依赖

rem ==================================================

echo [6/6] 检查前端 node_modules...

if not exist "%ROOT_DIR%frontend\node_modules" (

  echo [安装] 安装前端依赖 ^(npm install^)...

  pushd "%ROOT_DIR%frontend"

  call !NPM_CMD! install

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



rem ==================================================

rem  启动服务

rem ==================================================

echo.

echo ==================================================

echo  环境检查完成，正在启动服务...

echo ==================================================

echo.

echo [提示] Exness MT5 功能需要 MetaTrader 5 客户端已在本机运行

echo.

echo 启动后端 ^(conda env: %CONDA_ENV%, port: %BACKEND_PORT%^)...

for /f "tokens=*" %%p in ('where conda') do set "CONDA_EXE=%%p"

for %%p in ("%CONDA_EXE%") do set "CONDA_ROOT=%%~dpp"

set "CONDA_ACTIVATE=%CONDA_ROOT%activate.bat"

start "Quant Backend" /D "%ROOT_DIR%backend" cmd /k "call ""%CONDA_ACTIVATE%"" %CONDA_ENV% ^& uvicorn main:app --reload --host 0.0.0.0 --port %BACKEND_PORT%"

echo 启动前端 ^(port: %FRONTEND_PORT%^)...

start "Quant Frontend" /D "%ROOT_DIR%frontend" cmd /k "call !NPM_CMD! run dev"

echo [提示] 策略进程请在前端“黄金策略控制”面板手动启动

echo.

echo ==================================================

echo   服务已启动！

echo   后端 API :  http://127.0.0.1:%BACKEND_PORT%

echo   API 文档 :  http://127.0.0.1:%BACKEND_PORT%/docs

echo   前端看板 :  http://127.0.0.1:%FRONTEND_PORT%

echo   黄金策略 :  请在前端“黄金策略控制”面板启动

echo ==================================================

echo.

echo 按任意键关闭本窗口（服务仍在新窗口运行）...

pause >nul

