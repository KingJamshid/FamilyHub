<#
.SYNOPSIS
    Runs formatting checks, linting, type checking and tests for backend and frontend.
    Exits non-zero if anything fails.
#>
param([switch]$BackendOnly, [switch]$FrontendOnly)

. "$PSScriptRoot\common.ps1"

$failures = New-Object System.Collections.Generic.List[string]

function Invoke-Check([string]$Name, [scriptblock]$Command) {
    Write-Step $Name
    & $Command
    if ($LASTEXITCODE -eq 0) { Write-Ok $Name } else { Write-Fail $Name; $failures.Add($Name) }
}

if (-not $FrontendOnly) {
    $uv = Find-Uv
    if (-not $uv) { Write-Fail 'uv not found. Run .\scripts\setup.ps1 first.'; exit 1 }
    Push-Location $BackendDir
    try {
        Invoke-Check 'backend: ruff format' { & $uv run ruff format --check . }
        Invoke-Check 'backend: ruff lint' { & $uv run ruff check . }
        Invoke-Check 'backend: pyright' { & $uv run pyright }
        Invoke-Check 'backend: pytest' { & $uv run pytest }
    } finally { Pop-Location }
}

if (-not $BackendOnly) {
    Push-Location $FrontendDir
    try {
        Invoke-Check 'frontend: prettier' { npm run --silent format:check }
        Invoke-Check 'frontend: eslint' { npm run --silent lint }
        Invoke-Check 'frontend: typecheck' { npm run --silent typecheck }
        Invoke-Check 'frontend: vitest' { npm run --silent test }
    } finally { Pop-Location }
}

Write-Host ''
if ($failures.Count -gt 0) {
    Write-Fail "Failed: $($failures -join ', ')"
    exit 1
}
Write-Ok 'All checks passed'
