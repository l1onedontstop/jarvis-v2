# Start the Jarvis HUD overlay (Electron canvas version) if it is not already running.
$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root 'run\hud.pid'
New-Item -ItemType Directory -Force (Join-Path $root 'run') | Out-Null

$alive = $false
if (Test-Path $pidFile) {
    $oldPid = 0
    try { $oldPid = [int]((Get-Content $pidFile -Raw).Trim()) } catch {}
    if ($oldPid -gt 0) {
        $p = Get-Process -Id $oldPid
        if ($p -and $p.ProcessName -match 'electron') { $alive = $true }
    }
}

if (-not $alive) {
    $electron = Join-Path $root 'apps\hud-runtime\electron.exe'
    $appDir = Join-Path $root 'apps\hud'
    if ((Test-Path $electron) -and (Test-Path $appDir)) {
        Start-Process -FilePath $electron -ArgumentList ('"' + $appDir + '"') -WorkingDirectory $appDir -WindowStyle Hidden
    }
}
