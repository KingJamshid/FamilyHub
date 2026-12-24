<#
.SYNOPSIS
    Builds and installs pgvector for the local PostgreSQL 17 on Windows.

.DESCRIPTION
    1. Installs Visual Studio Build Tools (C++ workload) if missing (admin prompt; ~4-6 GB).
    2. Clones the given pgvector release from the official repository.
    3. Compiles it with MSVC (nmake /F Makefile.win).
    4. Copies it into PostgreSQL (admin prompt).

    Afterwards run .\scripts\setup.ps1 (or reset-db.ps1) so the bootstrap enables the
    'vector' extension in the Jarvis databases.

.PARAMETER Version
    pgvector release tag. Default: v1.0.0 (the version Jarvis is tested with).
#>
param(
    [string]$Version = 'v1.0.0',
    [string]$PgRoot = 'C:\Program Files\PostgreSQL\17'
)

. "$PSScriptRoot\common.ps1"

$vcvars = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat'

Write-Step 'Checking Visual Studio Build Tools'
if (-not (Test-Path $vcvars)) {
    Write-Host 'Installing Build Tools (C++ workload). Approve the admin prompt.'
    Invoke-Checked {
        winget install --id Microsoft.VisualStudio.2022.BuildTools -e --accept-source-agreements `
            --accept-package-agreements `
            --override '--quiet --wait --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended'
    } 'Build Tools install'
}
if (-not (Test-Path $vcvars)) { Write-Fail "vcvars64.bat not found at $vcvars"; exit 1 }
Write-Ok 'Build Tools'

if (-not (Test-Path "$PgRoot\include\server\postgres.h")) {
    Write-Fail "PostgreSQL server headers not found under $PgRoot"
    exit 1
}

$work = Join-Path $env:TEMP "pgvector-$Version"
Write-Step "Fetching pgvector $Version"
if (Test-Path $work) { Remove-Item -Recurse -Force $work }
Invoke-Checked { git clone --quiet --depth 1 --branch $Version https://github.com/pgvector/pgvector.git $work } 'git clone'

$build = Join-Path $work 'build-jarvis.cmd'
@"
@echo off
call "$vcvars" >nul || exit /b 1
set "PGROOT=$PgRoot"
cd /d "%~dp0"
if "%1"=="install" (nmake /nologo /F Makefile.win install > install.log 2>&1) else (nmake /nologo /F Makefile.win)
"@ | Set-Content -Path $build -Encoding ascii

Write-Step 'Compiling'
Invoke-Checked { cmd /c "`"$build`"" } 'pgvector build'
if (-not (Test-Path (Join-Path $work 'vector.dll'))) { Write-Fail 'vector.dll was not produced'; exit 1 }
Write-Ok 'Compiled vector.dll'

Write-Step 'Installing into PostgreSQL (approve the admin prompt)'
Start-Process cmd -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '/c', "`"$build`" install"
if (-not (Test-Path "$PgRoot\lib\vector.dll")) {
    Write-Fail "Install failed; see $work\install.log"
    exit 1
}
Write-Ok "pgvector $Version installed"
Write-Host 'Next: .\scripts\setup.ps1  (enables the extension in the Jarvis databases)'
