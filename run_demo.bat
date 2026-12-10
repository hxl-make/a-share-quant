@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

echo ============================================================
echo   aquant v0.1 - A股本地量化回测 一键启动脚本 (Windows)
echo ============================================================

cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3.12 -c "import struct,sys; sys.exit(0 if struct.calcsize('P')*8==64 else 1)" >nul 2>&1
    if !errorlevel!==0 set "PY_CMD=py -3.12"
)

if "%PY_CMD%"=="" (
    where python >nul 2>&1
    if %errorlevel%==0 (
        python -c "import struct,sys; sys.exit(0 if sys.version_info>=(3,12) and struct.calcsize('P')*8==64 else 1)" >nul 2>&1
        if !errorlevel!==0 set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [错误] 未检测到 64 位 Python 3.12 及以上版本。
    echo 请先访问 https://www.python.org/downloads/windows/ 下载并安装 64 位 Python 3.12，
    echo 安装时务必勾选 "Add python.exe to PATH"。
    pause
    exit /b 1
)

echo [1/3] 检测到 Python 环境: %PY_CMD%
if not exist ".venv\Scripts\python.exe" (
    echo [2/3] 正在创建独立虚拟环境 .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
    echo 正在安装依赖（默认优先尝试清华镜像，失败则回退官方源）...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
        echo 清华镜像安装失败，正在切换 PyPI 官方源重试...
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt
        if errorlevel 1 (
            echo [错误] 依赖安装失败，请检查网络连接。
            pause
            exit /b 1
        )
    )
) else (
    echo [2/3] 复用已有虚拟环境 .venv
)

echo [3/3] 正在运行 v0.1 默认回测（600000.SH 浦发银行 2023-11-01 ~ 2024-03-29）...
".venv\Scripts\python.exe" -m aquant demo %*
if errorlevel 1 (
    echo [错误] 回测运行失败，请查看上方提示信息。
    pause
    exit /b 1
)

if exist "reports\demo_600000_SH_ma_cross.html" (
    echo 正在用默认浏览器打开离线 HTML 报告...
    start "" "reports\demo_600000_SH_ma_cross.html"
)

echo 完成！按任意键退出。
pause >nul
