# 解除「来自网络」标记（SmartScreen / 杀软拦截）
# 只修改文件上的附加标记，不改动程序本身
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $root 'NTE-AutoMusic.exe'
$report = Join-Path $root '解除锁定-result.txt'

Write-Host ''
Write-Host '============================================================'
Write-Host '  解除「来自网络」标记（SmartScreen / 杀软拦截）'
Write-Host '============================================================'
Write-Host ''
Write-Host "  目标文件夹：$root"
Write-Host ''

# 1. 关掉正在运行的程序（否则文件被占用，标记删不掉）
Write-Host '[1/4] 关闭正在运行的程序...'
$procs = Get-Process -Name 'NTE-AutoMusic' -ErrorAction SilentlyContinue
if ($procs) {
    $procs | ForEach-Object { try { $_.Kill() } catch {} }
    Start-Sleep -Milliseconds 800
    Write-Host '      已结束正在运行的实例'
} else {
    Write-Host '      程序没有在运行'
}

# 2. 去掉只读属性
Write-Host '[2/4] 去掉只读属性...'
$readonly = 0
Get-ChildItem -LiteralPath $root -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.IsReadOnly) {
        try { $_.IsReadOnly = $false; $script:readonly++ } catch {}
    }
}
Write-Host "      处理了 $readonly 个只读文件"

# 3. 清除 MOTW
Write-Host '[3/4] 清除「来自网络」标记...'
$before = 0
$after = 0
$failed = New-Object System.Collections.ArrayList
Get-ChildItem -LiteralPath $root -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
    $f = $_.FullName
    $has = $false
    try { Get-Item -LiteralPath $f -Stream Zone.Identifier -ErrorAction Stop | Out-Null; $has = $true } catch {}
    if ($has) { $script:before++ }
    try {
        Unblock-File -LiteralPath $f -ErrorAction Stop
    } catch {
        [void]$failed.Add($f)
    }
    if ($f -ne $report) {
        try { Remove-Item -LiteralPath $f -Stream Zone.Identifier -ErrorAction SilentlyContinue } catch {}
    }
    $still = $false
    try { Get-Item -LiteralPath $f -Stream Zone.Identifier -ErrorAction Stop | Out-Null; $still = $true } catch {}
    if ($still) { $script:after++ }
}
Write-Host "      处理前有标记：$before 个"
Write-Host "      处理后仍有：$after 个"
if ($after -gt 0) {
    Write-Host '      有文件清不掉：可能仍被占用，或有安全软件在重新打标记'
} elseif ($before -eq 0) {
    Write-Host '      本来就没有网络标记 —— 那弹窗不是这个原因'
}

# 4. 写报告
Write-Host '[4/4] 写入报告...'
$lines = @()
$lines += "时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
$lines += "程序：$exe"
$lines += "存在：$(Test-Path -LiteralPath $exe)"
$motw = $false
try { Get-Item -LiteralPath $exe -Stream Zone.Identifier -ErrorAction Stop | Out-Null; $motw = $true } catch {}
$lines += "exe 仍有网络标记：$motw"
if (Test-Path -LiteralPath $exe) {
    $lines += "exe 只读：$((Get-Item -LiteralPath $exe).IsReadOnly)"
    $lines += "exe 大小：$((Get-Item -LiteralPath $exe).Length)"
}
$ss = (Get-ItemProperty 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer' -Name SmartScreenEnabled -ErrorAction SilentlyContinue).SmartScreenEnabled
$lines += "SmartScreen 开关：$ss"
$lines += "失败文件数：$($failed.Count)"
if ($failed.Count -gt 0) { $lines += ($failed -join "`r`n") }
$lines | Set-Content -LiteralPath $report -Encoding UTF8
Write-Host "      报告：$report"

Write-Host ''
Write-Host '============================================================'
if ($before -eq 0 -and $motw -eq $false) {
    Write-Host '  结论：文件上没有「来自网络」标记。'
    Write-Host '  如果启动仍要手动确认，那是杀毒软件/系统信誉在拦，'
    Write-Host '  需要把程序文件夹加入白名单，或手动点一次「仍要运行」。'
} else {
    Write-Host '  完成。现在双击 NTE-AutoMusic.exe 应该不会再被拦截。'
}
Write-Host '============================================================'
Write-Host ''
Read-Host '按回车关闭'