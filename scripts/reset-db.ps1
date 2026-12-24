<#
.SYNOPSIS
    Drops and recreates a Jarvis database, then re-runs migrations.
    DESTROYS ALL DATA in the target database.

.PARAMETER Target
    'test' (default) resets jarvis_test; 'dev' resets jarvis.

.PARAMETER Yes
    Required confirmation that you intend to delete the data.

.EXAMPLE
    .\scripts\reset-db.ps1 -Target test -Yes
#>
param(
    [ValidateSet('test', 'dev')][string]$Target = 'test',
    [string]$SuperUser = 'postgres',
    [string]$DbHost = 'localhost',
    [int]$Port = 5432,
    [switch]$Yes
)

. "$PSScriptRoot\common.ps1"

$database = if ($Target -eq 'dev') { 'jarvis' } else { 'jarvis_test' }
if (-not $Yes) {
    Write-Fail "This deletes all data in '$database'. Re-run with -Yes to confirm."
    exit 1
}

$psql = Find-Psql
$uv = Find-Uv
if (-not $psql -or -not $uv) { Write-Fail 'psql or uv not found. Run .\scripts\setup.ps1 first.'; exit 1 }

$envValues = Read-DotEnv (Join-Path $BackendDir '.env')
$ownerPassword = Get-PasswordFromUrl $envValues['DATABASE_MIGRATION_URL']
$appPassword = Get-PasswordFromUrl $envValues['DATABASE_URL']

Write-Step "Dropping database $database"
Invoke-Checked {
    & $psql -h $DbHost -p $Port -U $SuperUser -d postgres -q -v ON_ERROR_STOP=1 `
        -c "DROP DATABASE IF EXISTS $database WITH (FORCE)"
} 'drop database'

Write-Step 'Re-running bootstrap'
Push-Location $PostgresDir
try {
    Invoke-Checked {
        & $psql -h $DbHost -p $Port -U $SuperUser -d postgres -q `
            -v "owner_password=$ownerPassword" -v "app_password=$appPassword" `
            -f bootstrap.sql
    } 'PostgreSQL bootstrap'
} finally { Pop-Location }

Write-Step "Migrating $database"
$migrationUrl = if ($Target -eq 'dev') { $envValues['DATABASE_MIGRATION_URL'] } else { $envValues['TEST_DATABASE_MIGRATION_URL'] }
Push-Location $BackendDir
$previous = $env:DATABASE_MIGRATION_URL
try {
    $env:DATABASE_MIGRATION_URL = $migrationUrl
    Invoke-Checked { & $uv run alembic upgrade head } 'alembic upgrade'
} finally {
    $env:DATABASE_MIGRATION_URL = $previous
    Pop-Location
}
Write-Ok "$database reset"
