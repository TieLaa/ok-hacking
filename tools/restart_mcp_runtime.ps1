# 重启 MCP runtime（管理员）。
# 处理三件事：
#   1. 按连接记录杀掉旧 runtime：ok-script 3.0 起端口冲突会自动顺延，
#      `logs\mcp\connections\<pid>-<port>.json` 里存的是真实 pid，不能再假设 8765；
#      记录里 pid 已经死了就跳过；
#   2. 兜底：清掉 15 分钟内、路径为空或属于 ok-hacking 的 python 残渣
#      （ok 用单实例互斥量，旧进程假死且没写成记录时会让新实例起不来）；
#   3. 启动新 runtime。
Set-Location 'D:\workspace\ok-hacking'
Get-ChildItem logs\mcp\connections\*.json -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        $record = Get-Content $_.FullName -Raw | ConvertFrom-Json
        if ($record.pid -and $record.pid -gt 0) {
            Stop-Process -Id $record.pid -Force -ErrorAction SilentlyContinue
        }
    } catch { }
}
Get-Process python -ErrorAction SilentlyContinue |
    Where-Object {
        $_.StartTime -gt (Get-Date).AddMinutes(-15) -and
        (-not $_.Path -or $_.Path -like '*ok-hacking*')
    } |
    ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 3
$env:PYTHONIOENCODING = 'utf-8'
& .\.venv\Scripts\python.exe -m ok mcp --config src.config:config *> logs\mcp\runtime.log
