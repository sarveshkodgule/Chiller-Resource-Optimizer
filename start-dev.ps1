<#
.SYNOPSIS
  Starts local MongoDB (when MONGODB_URI is not set), FastAPI backend, and React + Vite frontend.
.USAGE
  .\start-dev.ps1
  # Optional Atlas override:
  $env:MONGODB_URI = "mongodb+srv://<user>:<pass>@<cluster>.mongodb.net/?retryWrites=true&w=majority"
  .\start-dev.ps1
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    throw "Python virtual environment not found at '$VenvPython'. Create .venv first."
}

# 1. Start local MongoDB service only if no custom MONGODB_URI (e.g. Atlas) is set.
if (-not $env:MONGODB_URI) {
    $mongoSvc = Get-Service -Name "MongoDB" -ErrorAction SilentlyContinue
    if ($null -ne $mongoSvc -and $mongoSvc.Status -ne "Running") {
        Write-Host "Starting local MongoDB service..." -ForegroundColor Cyan
        Start-Service -Name "MongoDB"
    } elseif ($null -ne $mongoSvc) {
        Write-Host "Local MongoDB service is already running." -ForegroundColor Green
    } else {
        Write-Host "Warning: MongoDB Windows service not found. API will still run (disconnected mode)." -ForegroundColor Yellow
    }
} else {
    Write-Host "Using custom MONGODB_URI from environment." -ForegroundColor Cyan
}

# 2. Launch FastAPI backend in a new PowerShell window.
$BackendCmd = @"
Set-Location '$BackendDir'
`$env:PYTHONPATH = 'src'
if ('$($env:MONGODB_URI)' -ne '') { `$env:MONGODB_URI = '$($env:MONGODB_URI)' }
if ('$($env:MONGODB_DB)' -ne '') { `$env:MONGODB_DB = '$($env:MONGODB_DB)' }
& '$VenvPython' -m uvicorn chiller_optimizer.api:app --reload --port 8000
"@
Start-Process powershell -ArgumentList "-NoExit", "-Command", $BackendCmd

# 3. Launch React + Vite frontend in a new PowerShell window.
$FrontendCmd = @"
Set-Location '$FrontendDir'
npm run dev
"@
Start-Process powershell -ArgumentList "-NoExit", "-Command", $FrontendCmd

Write-Host ""
Write-Host "Started Chiller Resource Optimizer dev stack:" -ForegroundColor Green
Write-Host "  Frontend : http://localhost:5173"
Write-Host "  API Docs : http://localhost:8000/docs"
Write-Host "  Health   : http://localhost:8000/api/health"
