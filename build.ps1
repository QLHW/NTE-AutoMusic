# 打包脚本：生成 onedir 版（dist\NTE-AutoMusic\），双击其中的 exe 即可运行
# 用法：powershell -ExecutionPolicy Bypass -File build.ps1
#
# 为什么用 onedir 而不是单文件：
#   * 启动快（不用每次解压到临时目录）
#   * 某些受限/沙箱环境里单文件解压会失败（本机就复现了）
#   * 杀软误报率更低
# 对外分发时把整个 dist\NTE-AutoMusic 文件夹打包成 zip 即可。

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch { }

$Py = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) {
    throw "找不到虚拟环境：$Py（请先创建 .venv 并安装依赖）"
}

Write-Host "== 1/4 安装 PyInstaller =="
& $Py -m pip install --disable-pip-version-check --no-input pyinstaller | Out-Null
if ($LASTEXITCODE -ne 0) { throw "PyInstaller install failed" }

# PyInstaller 清理 dist 时遇到只读文件会失败（从别处拷来的图片常带只读属性）
if (Test-Path 'dist') {
    Get-ChildItem 'dist' -Recurse -File -Force -ErrorAction SilentlyContinue |
        ForEach-Object { try { $_.IsReadOnly = $false } catch { } }
}

Write-Host "== 2/4 生成图标 =="
& $Py 'tools\make_icon.py'
if ($LASTEXITCODE -ne 0) { throw "icon failed" }

Write-Host "== 3/4 打包 =="
& $Py -m PyInstaller `
    --noconfirm --clean --onedir --windowed `
    --name NTE-AutoMusic `
    --paths src `
    --add-data "assets:assets" `
    --icon "assets\app.ico" `
    --collect-all windows_capture `
    --collect-submodules pystray `
    --hidden-import pystray._win32 `
    --hidden-import mutagen `
    --exclude-module dxcam `
    --exclude-module matplotlib `
    --exclude-module scipy `
    --noupx `
    run.py
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

Write-Host "== 4/4 组装发布目录 =="
$Dist = Join-Path $Root 'dist\NTE-AutoMusic'
if (-not (Test-Path (Join-Path $Dist 'NTE-AutoMusic.exe'))) { throw "no exe produced" }
New-Item -ItemType Directory -Force -Path (Join-Path $Dist 'Music') | Out-Null
Copy-Item (Join-Path $Root 'README.md') $Dist -Force
foreach ($extra in @('CHANGELOG.md', 'unlock.cmd', 'unlock.ps1', 'check_tray.cmd', 'check_tray.ps1', '加入杀软白名单.txt')) {
    if (Test-Path (Join-Path $Root $extra)) { Copy-Item (Join-Path $Root $extra) $Dist -Force }
}
if (Test-Path (Join-Path $Root 'docs')) {
    Copy-Item (Join-Path $Root 'docs') $Dist -Recurse -Force
}

$Size = [math]::Round(((Get-ChildItem $Dist -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 1)

# ---------- 5. 修复沙箱留下的完整性标签 ----------
# 本工程由受限进程生成，新建的文件会被打上 Low 完整性标签；
# 这样双击启动时进程也是 Low，托盘图标必然失败（资源管理器是 High）。
# 这里统一提到 Medium，并去掉 Everyone 的拒绝项。
Write-Host "== 5/5 修正文件完整性标签 =="
icacls $Dist /setintegritylevel "(OI)(CI)M" /T 2>&1 | Select-Object -Last 1
icacls $Dist /remove:d "Everyone" /T 2>&1 | Select-Object -Last 1
# ---- 6/6 自动部署到 E 盘（data 目录不覆盖，保留配置/样本/歌曲）----
$Deploy = 'E:\NTE-AutoMusic'
if (Test-Path 'E:\') {
    Write-Host "== 6/6 部署到 $Deploy =="
    robocopy $Dist $Deploy /E /XD "$Dist\data" /NFL /NDL /NJH /NJS /NP | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $Deploy 'data') | Out-Null
    # E 盘上的文件按盘默认标签（Medium），避免带到 D 盘那套受限标记
    # 注意：**不要**给部署目录设显式完整性标签，否则 Windows 会按标签给进程定级，托盘会被拒
    Write-Host "已部署：$Deploy"
}
Write-Host "输出目录: $Dist  (共 $Size MB)"
Write-Host "双击 $(Join-Path $Dist 'NTE-AutoMusic.exe') 即可运行"
