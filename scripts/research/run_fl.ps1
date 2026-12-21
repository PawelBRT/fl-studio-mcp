param([string]$Flp, [string]$Script, [string]$Out, [string]$Extra = "")
# Starts loopMIDI + FL on ONE scratch copy, runs one research script, closes FL only if its title shows the copy.
# Paths are relative to the repository root. Refuses when FL already runs.
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$full = Join-Path $repo $Flp
if (-not (Test-Path $full)) { "missing scratch file"; exit 1 }
if ($Flp -notlike "projects\_live-tests\*") { "not a scratch copy under projects\_live-tests"; exit 1 }
if (Get-Process FL64 -ErrorAction SilentlyContinue) { "FL already runs; refusing"; exit 1 }
if (-not (Get-Process loopMIDI -ErrorAction SilentlyContinue)) {
  Start-Process "C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe"; Start-Sleep 4 }
Start-Process "C:\Program Files\Image-Line\FL Studio 2026\FL64.exe" -ArgumentList "`"$full`""
Start-Sleep 40
$env:FL_BRIDGE_ENABLE_MIDI = "1"; $env:FL_BRIDGE_MIDI_PORT = "PostFader"
$env:FL_BRIDGE_ALLOW_DESKTOP_INPUT = "0"; $env:FL_BRIDGE_TIMEOUT = "120"
$env:PYTHONPATH = "$repo;$repo\scripts;$repo\scripts\research"
Set-Location $repo
$argsList = @("-B", $Script, $Out, $Flp)
if ($Extra) { $argsList += $Extra.Split(" ") }
& "$repo\.venv\Scripts\python.exe" @argsList 2>&1 | ForEach-Object { "$_" -replace 'Users\\[^\\]+', 'Users\<user>' }
"exit code: $LASTEXITCODE"
$name = [IO.Path]::GetFileName($full)
$fl = Get-Process FL64 -ErrorAction SilentlyContinue
if ($fl -and ($fl | Where-Object { $_.MainWindowTitle -like "$name - FL Studio*" })) { $fl | Stop-Process -Force; "FL closed (title showed the scratch copy)" }
elseif ($fl) { "FL left running: title does not show the scratch copy" }
