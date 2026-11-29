$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$log  = Join-Path $root 'data\logs\nte-automusic.log'
$out  = Join-Path $root '托盘检查结果.txt'
$game = Join-Path $root 'game_path.txt'
$gameExe = 'D:\Neverness To Everness\Client\WindowsNoEditor\HT\Binaries\win64\HTGame.exe'
if (Test-Path $game) { $t = (Get-Content $game -Raw -Encoding UTF8).Trim(); if ($t) { $gameExe = $t } }

function W($s) { $s | Out-File $out -Append -Encoding UTF8 }
"托盘检查  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')" | Out-File $out -Encoding UTF8
W "程序目录：$root"

# 记录日志当前位置，只看之后新产生的行
$offset = 0
if (Test-Path $log) { $offset = (Get-Item $log).Length }

W ""
W "[1/4] 结束旧实例"
Get-Process NTE-AutoMusic -ErrorAction SilentlyContinue | ForEach-Object { try { $_.Kill() } catch {} }
Start-Sleep -Seconds 2

W "[2/4] 检查异环是否在运行"
$g = Get-Process HTGame -ErrorAction SilentlyContinue
if (-not $g) {
    W "      异环没在跑，正在启动它（约 20 秒）..."
    if (Test-Path $gameExe) {
        Start-Process -FilePath $gameExe -ArgumentList '/Game/LoginAndCreate/Map/Updater/Updater_P','-SAVEWINPOS=1'
        Start-Sleep -Seconds 22
        $g = Get-Process HTGame -ErrorAction SilentlyContinue
    } else {
        W "      找不到游戏路径：$gameExe"
    }
}
W ("      异环进程数：" + (@($g).Count))

W "[3/4] 通过计划任务启动（高权限，无弹窗）"
$r = schtasks /Run /TN "NTE-AutoMusic" 2>&1
W ("      " + ($r | Out-String).Trim())
Start-Sleep -Seconds 20

W "[4/4] 收集结果"
$procs = Get-CimInstance Win32_Process -Filter "Name='NTE-AutoMusic.exe'" -ErrorAction SilentlyContinue
W ""
W "=== 进程 ==="
if ($procs) {
    foreach ($p in $procs) {
        $tail = $p.CommandLine.Substring([Math]::Max(0, $p.CommandLine.Length - 12))
        W "PID $($p.ProcessId)  ...$tail"
    }
} else { W "（没有进程在跑）" }

$newLines = @()
if (Test-Path $log) {
    $fs = [System.IO.File]::Open($log, 'Open', 'Read', 'ReadWrite')
    try {
        $fs.Seek($offset, 'Begin') | Out-Null
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $newLines = $sr.ReadToEnd() -split "`r?`n"
    } finally { $fs.Close() }
}
W ""
W "=== 本次新增日志（托盘相关）==="
$tray = $newLines | Where-Object { $_ -match '托盘|拉起|监听模式' }
if ($tray) { $tray | ForEach-Object { W $_ } } else { W "（没有托盘相关日志）" }

W ""
W "=== 结论 ==="
$hasMain = $procs | Where-Object { $_.CommandLine -notmatch '--watch' }
$joined = ($newLines -join "`n")
if ($joined -match '托盘图标已加入任务栏') {
    W "成功！托盘图标已加入任务栏 —— 请看右下角 ^ 折叠区，把图标拖到任务栏即可。"
} elseif ($joined -match 'NIM_ADD') {
    W "失败：即使是计划任务启动，进程权限仍然不够，无法加托盘图标。"
} elseif (-not $hasMain) {
    W "主程序没有被拉起（异环可能还没完全启动），请等异环进入游戏界面前后再运行本脚本。"
} else {
    W "主程序已启动，但没有托盘相关日志，请重新运行一次。"
}
Start-Process notepad.exe $out