# Waits until Claude Desktop is fully closed, then points its config at the fl-studio server.
# Claude Desktop rewrites claude_desktop_config.json from memory while it runs, so the edit must
# happen while no claude.exe process exists. Log: state\switch-claude.log
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$log = Join-Path $root 'state\switch-claude.log'
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
"$(Get-Date -Format s) waiting for Claude Desktop to close" | Add-Content $log
$deadline = (Get-Date).AddHours(12)
while ((Get-Process claude -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
if (Get-Process claude -ErrorAction SilentlyContinue) { "$(Get-Date -Format s) gave up after 12 h" | Add-Content $log; exit 1 }
Start-Sleep -Seconds 3
$python = Join-Path $root '.venv\Scripts\python.exe'
& $python -B (Join-Path $root 'scripts\switch_clients.py') apply 2>&1 | ForEach-Object { "$(Get-Date -Format s) $_" } | Add-Content $log
"$(Get-Date -Format s) done; start Claude Desktop again" | Add-Content $log
