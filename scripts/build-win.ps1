# 保资料下锁工具 Windows 打包脚本（必须在 Windows 机器上执行，PyInstaller 无法跨平台出 exe）
# 前置条件：
#   1. Windows 10/11，已安装 Python 3.10+（python.org 安装包，勾选 Add to PATH，自带 tkinter）
#   2. 已安装 Apple 设备支持：官网完整版 iTunes（Microsoft Store 版缺少可被工具使用的 USB 驱动组件）
#   3. 在本仓库根目录执行
# 用法：powershell -ExecutionPolicy Bypass -File scripts\build-win.ps1

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "== 1/3 创建虚拟环境并安装依赖 =="
if (-not (Test-Path ".venv")) { python -m venv .venv }
& ".venv\Scripts\python.exe" -m pip install --upgrade pip
& ".venv\Scripts\python.exe" -m pip install . pyinstaller

Write-Host "== 2/3 PyInstaller 打包（只出图形向导版，命令行版不再对外分发）=="
# 入口必须走包外的 entry_gui.py：直接喂 gui.py 会丢包上下文，运行时报相对导入断链
& ".venv\Scripts\pyinstaller.exe" --noconfirm --clean `
    --name "保资料下锁" `
    --windowed `
    --collect-all pymobiledevice3 `
    --copy-metadata pyimg4 `
    --copy-metadata apple-compress `
    --copy-metadata hyperframe `
    --copy-metadata MarkupSafe `
    --copy-metadata opentelemetry-api `
    --copy-metadata prompt_toolkit `
    --copy-metadata urllib3 `
    --copy-metadata click `
    entry_gui.py

Write-Host "== 3/3 冒烟测试 =="
Start-Process ".\dist\保资料下锁\保资料下锁.exe"
Write-Host "GUI 已启动：窗口正常出现即打包成功，直接关闭即可。"
Write-Host "产物：dist\保资料下锁\（图形版）"
Write-Host "发布步骤：升版本号 -> 重新打包 -> exe 上传下载位置 ->"
Write-Host "同步 web/mdmweb/public/apd/latest.json（version/url）-> 随前端发布上线。"
