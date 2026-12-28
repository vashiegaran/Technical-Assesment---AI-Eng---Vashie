param(
    [ValidateSet('start', 'stop', 'status', 'logs')]
    [string]$Action = 'start'
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$composeFile = Join-Path $root 'compose.yaml'
$envFile = Join-Path $root '.env'

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker was not found. Install Docker Desktop and start it before running this script.'
}

& docker compose version | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Compose is unavailable. Update Docker Desktop and try again.'
}

& docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker is not running. Start Docker Desktop and wait for it to be ready.'
}

if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
    Copy-Item -LiteralPath (Join-Path $root '.env.example') -Destination $envFile
    Write-Host 'Created .env with an empty provider key; the application will use mock mode on first initialization.'
}

$composeArgs = @('compose', '--project-directory', $root, '-f', $composeFile)
switch ($Action) {
    'start' { $composeArgs += @('up', '--detach', '--build') }
    'stop' { $composeArgs += @('down') }
    'status' { $composeArgs += @('ps') }
    'logs' { $composeArgs += @('logs', '--follow') }
}

& docker @composeArgs
if ($LASTEXITCODE -ne 0) {
    throw "Docker Compose $Action failed (exit code $LASTEXITCODE)."
}

if ($Action -eq 'start') {
    Write-Host 'Dashboard: http://localhost:3000 | API: http://localhost:8000'
    Write-Host 'The ingestion worker may need additional time to download embedding models on first startup.'
}