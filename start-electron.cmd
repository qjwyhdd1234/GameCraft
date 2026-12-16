@echo off
chcp 65001 >nul
setlocal
set "REPO_ROOT=%~dp0"
set "SRC_DIR=%~dp0electron"
set "RUNTIME_DIR=%LOCALAPPDATA%\GameAgentStudio\electron"
if not exist "%RUNTIME_DIR%" mkdir "%RUNTIME_DIR%"

set "NEED_INSTALL=0"
if not exist "%RUNTIME_DIR%\node_modules\electron\dist\electron.exe" set "NEED_INSTALL=1"
if not exist "%RUNTIME_DIR%\package.json" (
  set "NEED_INSTALL=1"
) else (
  fc /b "%SRC_DIR%\package.json" "%RUNTIME_DIR%\package.json" >nul 2>&1
  if errorlevel 1 set "NEED_INSTALL=1"
)

copy /y "%SRC_DIR%\package.json" "%RUNTIME_DIR%\package.json" >nul
copy /y "%SRC_DIR%\main.js" "%RUNTIME_DIR%\main.js" >nul
copy /y "%SRC_DIR%\preload.js" "%RUNTIME_DIR%\preload.js" >nul
if exist "%REPO_ROOT%assets\dreamcraft_prism_v2.ico" (
  copy /y "%REPO_ROOT%assets\dreamcraft_prism_v2.ico" "%RUNTIME_DIR%\dreamcraft_prism_v2.ico" >nul
)

if not defined ELECTRON_MIRROR set "ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/"
if "%NEED_INSTALL%"=="1" (
  echo [造梦工坊] 正在安装或更新 Electron 单窗口一体壳依赖到 %RUNTIME_DIR% ...
  pushd "%RUNTIME_DIR%"
  call npm.cmd install --no-audit --no-fund
  if errorlevel 1 (
    popd
    echo [错误] Electron 安装失败，请确认本机已安装 Node.js。
    pause
    exit /b 1
  )
  popd
)

set "DREAMCRAFT_REPO_ROOT=%REPO_ROOT%"
start "" "%RUNTIME_DIR%\node_modules\electron\dist\electron.exe" "%RUNTIME_DIR%"
endlocal
