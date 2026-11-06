@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ==============================================
echo          HFS 文件管理器 - 打包脚本
echo ==============================================
echo.

rem ---------- 0. 检查 Python ----------
where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3 并勾选 Add to PATH
    goto :fail
)

for /f "delims=" %%v in ('python -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "PYVER=%%v"
echo 使用 Python !PYVER!
echo.

rem ---------- 1. 确定打包用的解释器 ----------
rem 优先使用当前 Python（已装 PyInstaller 时最快）；否则回退到 venv
set "USE_VENV=0"
python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 set "USE_VENV=1"

if "!USE_VENV!"=="1" (
    echo [1/4] 当前 Python 缺少 PyInstaller，改用虚拟环境
    if not exist "venv\Scripts\python.exe" (
        echo       创建虚拟环境 venv ...
        python -m venv venv
        if errorlevel 1 (
            echo [错误] 创建虚拟环境失败
            goto :fail
        )
    )
    call "venv\Scripts\activate.bat"
    if errorlevel 1 (
        echo [错误] 激活虚拟环境失败
        goto :fail
    )
    echo       安装依赖 ...
    python -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败
        goto :fail
    )
    echo       安装 PyInstaller ...
    python -m pip install --disable-pip-version-check pyinstaller
    if errorlevel 1 (
        echo [错误] PyInstaller 安装失败
        goto :fail
    )
) else (
    echo [1/4] 当前 Python 已自带 PyInstaller，直接使用
)

rem ---------- 2. 检查打包配置 ----------
echo [2/4] 检查打包配置 ...
if not exist "hfs.spec" (
    echo [错误] 找不到 hfs.spec
    goto :fail
)
if not exist "templates\index.html" (
    echo [错误] 找不到 templates\index.html
    goto :fail
)

rem ---------- 3. 清理旧产物并打包 ----------
echo [3/4] 打包应用（约需 1-2 分钟）...
if exist "build" rmdir /s /q "build" >nul 2>nul
if exist "dist\HFSManager.exe" del /q "dist\HFSManager.exe" >nul 2>nul

python -m PyInstaller hfs.spec --noconfirm --clean
if errorlevel 1 (
    echo [错误] 打包失败，请查看上面的日志
    goto :fail
)

rem ---------- 4. 校验产物 ----------
echo [4/4] 校验产物 ...
if not exist "dist\HFSManager.exe" (
    echo [错误] 未生成 dist\HFSManager.exe
    goto :fail
)

for %%F in ("dist\HFSManager.exe") do (
    set "EXESIZE=%%~zF"
    set "EXETIME=%%~tF"
)
echo.
echo ==============================================
echo  打包完成
echo  产物: dist\HFSManager.exe
echo  大小: !EXESIZE! 字节
echo  时间: !EXETIME!
echo ==============================================
echo.
echo 提示: 修改源码后必须重新运行本脚本，exe 才会生效。
pause
exit /b 0

:fail
echo.
echo ==============================================
echo  打包未完成，请根据上面的提示排查。
echo ==============================================
pause
exit /b 1
