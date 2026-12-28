<#
.SYNOPSIS
    Runs Jarvis for real use: the API on http://127.0.0.1:8000 serving the built web app
    (the Cloudflare tunnel publishes it, e.g. https://jarvis.example.uk).

.DESCRIPTION
    Builds the web app first if it hasn't been built (or -Build forces a rebuild), applies
    database migrations, then runs the API without auto-reload. Output goes to
    backend\var\logs\jarvis.log. Used by the logon task (install-startup.ps1); you can also
    run it by hand. Stop it by ending the task, or closing its window.
#>
param([int]$ApiPort = 8000, [switch]$Build)

. "$PSScriptRoot\common.ps1"

$uv = Find-Uv
if (-not $uv) { Write-Fail 'uv not found. Run .\scripts\setup.ps1 first.'; exit 1 }
if (-not (Test-Path (Join-Path $BackendDir '.env'))) {
    Write-Fail 'backend/.env missing. Run .\scripts\setup.ps1 first.'
    exit 1
}

$dist = Join-Path $FrontendDir 'dist\index.html'
if ($Build -or -not (Test-Path $dist)) {
    Write-Step 'Building the web app'
    Push-Location $FrontendDir
    try { Invoke-Checked { npm run build } } finally { Pop-Location }
}

$logs = Join-Path $BackendDir 'var\logs'
New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs 'jarvis.log'

Push-Location $BackendDir
try {
    Write-Step 'Applying database migrations'
    Invoke-Checked { & $uv run alembic upgrade head }
    Write-Step "Starting Jarvis on http://127.0.0.1:$ApiPort (log: $log)"
    # The tunnel connects from this PC, so only local forwarded headers are trusted.
    # cmd's redirection keeps the log plain text and complete (PowerShell 5's doesn't).
    $env:PYTHONUNBUFFERED = '1'
    $run = "`"$uv`" run uvicorn app.main:create_app --factory --host 127.0.0.1 --port $ApiPort" +
        " --proxy-headers --forwarded-allow-ips 127.0.0.1 --timeout-graceful-shutdown 5"
    & cmd.exe /d /c "$run >> `"$log`" 2>&1"
} finally {
    Pop-Location
}
