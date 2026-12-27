<#
.SYNOPSIS
    One-time developer setup for Jarvis on Windows (no Docker).

.DESCRIPTION
    1. Checks prerequisites (Python 3.13+, Node 20+, uv, PostgreSQL client).
    2. Installs backend (uv) and frontend (npm) dependencies.
    3. Creates backend/.env from .env.example with freshly generated secrets.
    4. Bootstraps PostgreSQL roles and databases (prompts for the postgres superuser password).
    5. Runs database migrations for the dev and test databases.

    Safe to re-run: existing .env values and database data are kept.

.PARAMETER SuperUser
    PostgreSQL superuser used only for the one-off bootstrap. Default: postgres.

.PARAMETER SkipDatabase
    Install dependencies and create .env only.
#>
param(
    [string]$SuperUser = 'postgres',
    [string]$DbHost = 'localhost',
    [int]$Port = 5432,
    [switch]$SkipDatabase
)

. "$PSScriptRoot\common.ps1"

Write-Step 'Checking prerequisites'

$python = Get-Command py -ErrorAction SilentlyContinue
if (-not $python) { Write-Fail 'Python launcher (py) not found. Install Python 3.13+.'; exit 1 }
$pyVersion = (& py -3 -c "import sys; print('%d.%d' % sys.version_info[:2])")
if ([version]$pyVersion -lt [version]'3.13') { Write-Fail "Python $pyVersion found; 3.13+ required."; exit 1 }
Write-Ok "Python $pyVersion"

$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) { Write-Fail 'Node.js not found. Install Node 20+ (LTS).'; exit 1 }
$nodeMajor = [int]((& node --version).TrimStart('v').Split('.')[0])
if ($nodeMajor -lt 20) { Write-Fail "Node $nodeMajor found; 20+ required."; exit 1 }
Write-Ok "Node $(& node --version)"

$uv = Find-Uv
if (-not $uv) { Write-Fail 'uv not found. Install with: winget install astral-sh.uv'; exit 1 }
Write-Ok "uv ($uv)"

$psql = Find-Psql
if (-not $SkipDatabase) {
    if (-not $psql) {
        Write-Fail 'PostgreSQL client (psql) not found. Install with: winget install PostgreSQL.PostgreSQL.17'
        exit 1
    }
    Write-Ok "psql ($psql)"
}

Write-Step 'Installing backend dependencies'
Push-Location $BackendDir
try { Invoke-Checked { & $uv sync } 'uv sync' } finally { Pop-Location }

Write-Step 'Installing frontend dependencies'
Push-Location $FrontendDir
try { Invoke-Checked { npm ci } 'npm ci' } finally { Pop-Location }

Write-Step 'Configuring backend/.env'
$envFile = Join-Path $BackendDir '.env'
if (Test-Path $envFile) {
    Write-Skip 'backend/.env already exists; leaving it unchanged'
} else {
    $ownerPassword = New-RandomSecret 24
    $appPassword = New-RandomSecret 24
    $jwtSecret = New-RandomSecret 48
    $content = Get-Content (Join-Path $BackendDir '.env.example') -Raw
    $content = $content -replace 'jarvis_owner:change-me@', "jarvis_owner:$ownerPassword@"
    $content = $content -replace 'jarvis_app:change-me@', "jarvis_app:$appPassword@"
    $content = $content -replace '(?m)^JWT_SECRET=.*$', "JWT_SECRET=$jwtSecret"
    $keyBytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($keyBytes)
    $fernetKey = [Convert]::ToBase64String($keyBytes).Replace('+', '-').Replace('/', '_')
    $content = $content -replace '(?m)^INTEGRATION_ENCRYPTION_KEYS=.*$', "INTEGRATION_ENCRYPTION_KEYS=$fernetKey"
    $content = $content -replace 'localhost:5432', "${DbHost}:$Port"
    [System.IO.File]::WriteAllText($envFile, $content, (New-Object System.Text.UTF8Encoding $false))
    Write-Ok 'Created backend/.env with generated secrets'
}

# WhatsApp secrets (Phase 4b). Generated once; existing values are kept.
$envText = [System.IO.File]::ReadAllText($envFile)
foreach ($name in @('WHATSAPP_VERIFY_TOKEN', 'WHATSAPP_BRIDGE_SECRET')) {
    if ($envText -notmatch "(?m)^$name=\S") {
        $value = New-RandomSecret 40
        if ($envText -match "(?m)^$name=.*$") {
            $envText = $envText -replace "(?m)^$name=.*$", "$name=$value"
        } else {
            $envText = $envText.TrimEnd() + "`n$name=$value`n"
        }
        Write-Ok "Generated $name"
    }
}
[System.IO.File]::WriteAllText($envFile, $envText, (New-Object System.Text.UTF8Encoding $false))

# Web push keys (Phase 4b). Generated once; an existing pair is kept.
$envText = [System.IO.File]::ReadAllText($envFile)
if ($envText -notmatch '(?m)^VAPID_PRIVATE_KEY=\S') {
    Push-Location $BackendDir
    try { $vapid = & $uv run python -m app.messaging.keys } finally { Pop-Location }
    foreach ($line in $vapid) {
        $name = $line.Split('=')[0]
        if ($envText -match "(?m)^$name=.*$") {
            $envText = $envText -replace "(?m)^$name=.*$", $line
        } else {
            $envText = $envText.TrimEnd() + "`n$line`n"
        }
    }
    [System.IO.File]::WriteAllText($envFile, $envText, (New-Object System.Text.UTF8Encoding $false))
    Write-Ok 'Generated web push (VAPID) keys'
}

if ($SkipDatabase) {
    Write-Skip 'Database bootstrap (-SkipDatabase)'
    exit 0
}

Write-Step "Bootstrapping PostgreSQL roles and databases (as '$SuperUser')"
$envValues = Read-DotEnv $envFile
$ownerPassword = Get-PasswordFromUrl $envValues['DATABASE_MIGRATION_URL']
$appPassword = Get-PasswordFromUrl $envValues['DATABASE_URL']
if (-not $ownerPassword -or -not $appPassword) { Write-Fail 'Could not read database passwords from backend/.env'; exit 1 }

Write-Host "psql will prompt for the '$SuperUser' password (set when PostgreSQL was installed)."
Push-Location $PostgresDir
try {
    Invoke-Checked {
        & $psql -h $DbHost -p $Port -U $SuperUser -d postgres -q `
            -v "owner_password=$ownerPassword" -v "app_password=$appPassword" `
            -f bootstrap.sql
    } 'PostgreSQL bootstrap'
} finally { Pop-Location }
Write-Ok 'Roles jarvis_owner / jarvis_app and databases jarvis / jarvis_test ready'

Write-Step 'Running migrations'
Push-Location $BackendDir
try {
    Invoke-Checked { & $uv run alembic upgrade head } 'alembic upgrade (jarvis)'
    $previous = $env:DATABASE_MIGRATION_URL
    $env:DATABASE_MIGRATION_URL = $envValues['TEST_DATABASE_MIGRATION_URL']
    try { Invoke-Checked { & $uv run alembic upgrade head } 'alembic upgrade (jarvis_test)' }
    finally { $env:DATABASE_MIGRATION_URL = $previous }
} finally { Pop-Location }

Write-Step 'Setup complete'
Write-Host 'Start the app with:  .\scripts\dev.ps1'
Write-Host 'Run all checks with: .\scripts\test.ps1'
