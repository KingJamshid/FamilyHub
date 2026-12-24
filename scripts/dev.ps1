<#
.SYNOPSIS
    Starts the Jarvis API (http://localhost:8000) in a new window and the frontend
    (http://localhost:5173) in this window.
#>
param([int]$ApiPort = 8000)

. "$PSScriptRoot\common.ps1"

$uv = Find-Uv
if (-not $uv) { Write-Fail 'uv not found. Run .\scripts\setup.ps1 first.'; exit 1 }
if (-not (Test-Path (Join-Path $BackendDir '.env'))) {
    Write-Fail 'backend/.env missing. Run .\scripts\setup.ps1 first.'
    exit 1
}

Write-Step "Starting API on http://localhost:$ApiPort (new window)"
$apiCommand = "Set-Location '$BackendDir'; & '$uv' run uvicorn app.main:create_app --factory --reload --reload-dir app --timeout-graceful-shutdown 3 --host 127.0.0.1 --port $ApiPort"
Start-Process powershell -ArgumentList '-NoExit', '-Command', $apiCommand | Out-Null

Write-Step 'Starting frontend on http://localhost:5173'
Push-Location $FrontendDir
try { npm run dev } finally { Pop-Location }
