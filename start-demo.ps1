#Requires -Version 7.0
[CmdletBinding()]
param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'This demo launcher requires Windows.' }
$credentials = Join-Path $PSScriptRoot '.demo/docker-credentials.xml'
$exe = Join-Path $PSScriptRoot 'dist/ui-theme-check/HubAnalytics/HubAnalytics.exe'
if (-not (Test-Path -LiteralPath $credentials -PathType Leaf)) {
    throw 'Local demo credentials are missing. See the PostgreSQL setup section in README.md.'
}
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw 'The demo EXE is missing. Build it with PyInstaller as described in README.md.'
}

docker start hub-postgres | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop and check that the hub-postgres container exists.' }
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    docker exec hub-postgres pg_isready -q -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds 1
}
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL in hub-postgres is not ready.' }

$account = Import-Clixml -LiteralPath $credentials
$settings = @{
    PGHOST = '127.0.0.1'
    PGPORT = '5432'
    PGDATABASE = 'hub_demo'
    PGSSLMODE = 'prefer'
    PGSSLROOTCERT = $null
    PGUSER = $account.Reader.UserName
    PGPASSWORD = $account.Reader.GetNetworkCredential().Password
    HUB_CACHE_SCHEMA = 'hub_cache_kiosk01'
    HUB_CACHE_PGUSER = $account.Cache.UserName
    HUB_CACHE_PGPASSWORD = $account.Cache.GetNetworkCredential().Password
}
$previous = @{}
try {
    foreach ($key in $settings.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $settings[$key], 'Process')
    }
    $launchArgs = if ($NoBrowser) { @('--no-browser') } else { @() }
    & $exe @launchArgs
    if ($LASTEXITCODE -ne 0) { throw "App exited with code $LASTEXITCODE." }
} finally {
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
    }
}
