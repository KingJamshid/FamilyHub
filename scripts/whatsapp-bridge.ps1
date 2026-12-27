<#
.SYNOPSIS
    Runs the WhatsApp linked-device bridge (WHATSAPP_MODE=personal).

.DESCRIPTION
    Reads WHATSAPP_BRIDGE_SECRET from backend/.env, installs the bridge's packages the
    first time, and starts it. The first run shows a QR code: on the Jarvis phone, open
    WhatsApp > Settings > Linked devices > Link a device and scan it. The session is kept
    in bridge/whatsapp/auth (private; never commit or share it).

    Automating a personal WhatsApp account is against WhatsApp's terms and the number can
    be banned. Use the dedicated Jarvis SIM. See Documents/adr/0008.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$bridge = Join-Path $root 'bridge/whatsapp'
$envFile = Join-Path $root 'backend/.env'

$secret = (Get-Content $envFile | Where-Object { $_ -match '^WHATSAPP_BRIDGE_SECRET=' }) -replace '^WHATSAPP_BRIDGE_SECRET=', ''
if (-not $secret) { throw 'WHATSAPP_BRIDGE_SECRET is empty in backend/.env. Run scripts/setup.ps1 first.' }
$api = (Get-Content $envFile | Where-Object { $_ -match '^API_PORT=' }) -replace '^API_PORT=', ''
if (-not $api) { $api = '8000' }

Push-Location $bridge
try {
    if (-not (Test-Path 'node_modules')) { npm ci --no-audit --no-fund }
    $env:WHATSAPP_BRIDGE_SECRET = $secret
    $env:JARVIS_API_URL = "http://127.0.0.1:$api"
    node index.mjs
} finally {
    Pop-Location
}
