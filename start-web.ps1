param([int]$Port = 8765)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) { throw 'Create .venv and install project dependencies first. See README.md.' }
$env:PYTHONUTF8 = '1'
try {
    $existingService = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/status" -TimeoutSec 2
    if ($existingService.mode -eq 'local' -and $existingService.name -like '*MetaEye') {
        Write-Host "MetaEye is already running: http://127.0.0.1:$Port"
        Start-Process "http://127.0.0.1:$Port"
        exit 0
    }
} catch { }
Write-Host "MetaEye: http://127.0.0.1:$Port"
Write-Host 'Keep this window open. Press Ctrl+C to stop.'
& $pythonExe -m uvicorn webapp.server:app --host 127.0.0.1 --port $Port
exit $LASTEXITCODE
