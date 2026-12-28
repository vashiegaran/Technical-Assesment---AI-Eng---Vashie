param(
    [ValidateSet(3000, 3100)]
    [int]$FrontendPort = 3000
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$web = Join-Path $root 'web'
$python = Join-Path $root 'api\.venv\Scripts\python.exe'
$next = Join-Path $web 'node_modules\next\dist\bin\next'
$envFile = Join-Path $root '.env'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Python environment not found. Create api\.venv and install api/requirements.txt first.'
}
if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    throw 'npm.cmd was not found. Install Node.js and ensure npm is on PATH.'
}
if (-not (Test-Path -LiteralPath $next -PathType Leaf)) {
    throw 'Frontend dependencies not found. Run: npm install --prefix web'
}
foreach ($port in @(8000, $FrontendPort)) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $port is already in use. Stop the existing service before starting another."
    }
}

$api = $null
$frontend = $null
$previousApiUrl = $env:NEXT_PUBLIC_API_URL
try {
    $apiArgs = @('-m', 'uvicorn', 'api.main:app', '--host', '127.0.0.1', '--port', '8000')
    if (Test-Path -LiteralPath $envFile -PathType Leaf) {
        $apiArgs += @('--env-file', '.env')
    }
    else {
        Write-Warning 'No .env file found. The API will use the existing environment and saved provider settings.'
    }
    $api = Start-Process -FilePath $python -ArgumentList $apiArgs -WorkingDirectory $root -NoNewWindow -PassThru

    $env:NEXT_PUBLIC_API_URL = 'http://localhost:8000'
    $frontendArgs = @('/d', '/c', "npm.cmd run dev -- --port $FrontendPort")
    $frontend = Start-Process -FilePath $env:ComSpec -ArgumentList $frontendArgs -WorkingDirectory $web -NoNewWindow -PassThru

    Write-Host "API: http://localhost:8000 | Dashboard: http://localhost:$FrontendPort"
    Write-Host 'Press Ctrl+C to stop the services started by this script.'
    while ($true) {
        $api.Refresh()
        $frontend.Refresh()
        if ($api.HasExited) { throw "API process exited with code $($api.ExitCode)." }
        if ($frontend.HasExited) { throw "Frontend process exited with code $($frontend.ExitCode)." }
        Start-Sleep -Seconds 1
    }
}
finally {
    $env:NEXT_PUBLIC_API_URL = $previousApiUrl
    foreach ($process in @($frontend, $api)) {
        if ($null -ne $process) {
            $process.Refresh()
            if (-not $process.HasExited) {
                & taskkill.exe /PID $process.Id /T /F 2>$null | Out-Null
            }
        }
    }
}