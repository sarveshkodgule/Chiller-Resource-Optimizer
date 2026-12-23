<#
.SYNOPSIS
  Starts local MongoDB (when MONGODB_URI is not set), FastAPI backend, and React + Vite frontend
  in the current terminal (no extra PowerShell windows). Press Ctrl+C to stop both servers.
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
        Write-Host "Warning: MongoDB Windows service not found. The app will keep data in memory until it stops." -ForegroundColor Yellow
    }
} else {
    Write-Host "Using custom MONGODB_URI from environment." -ForegroundColor Cyan
}

# 2. Configure backend PYTHONPATH and start both servers in this terminal.
$env:PYTHONPATH = "src"
$backendProc = Start-Process -FilePath $VenvPython `
    -ArgumentList "-m", "uvicorn", "chiller_optimizer.api:app", "--reload", "--port", "8000" `
    -WorkingDirectory $BackendDir `
    -NoNewWindow -PassThru

$frontendProc = Start-Process -FilePath "npm.cmd" `
    -ArgumentList "run", "dev" `
    -WorkingDirectory $FrontendDir `
    -NoNewWindow -PassThru

Write-Host ""
Write-Host "===============================================" -ForegroundColor Green
Write-Host "  Chiller Design Planner is running" -ForegroundColor Green
Write-Host "===============================================" -ForegroundColor Green
Write-Host "  Frontend : http://localhost:5173"
Write-Host "  Backend  : http://localhost:8000"
Write-Host "  API Docs : http://localhost:8000/docs"
Write-Host "  Health   : http://localhost:8000/api/health"
Write-Host "===============================================" -ForegroundColor Green
Write-Host "Press Ctrl+C to stop both servers." -ForegroundColor DarkGray
Write-Host ""

try {
    Wait-Process -Id $backendProc.Id, $frontendProc.Id
} finally {
    Write-Host ""
    Write-Host "Stopping dev servers..." -ForegroundColor Yellow
    if ($backendProc -and -not $backendProc.HasExited) {
        Stop-Process -Id $backendProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($frontendProc -and -not $frontendProc.HasExited) {
        Stop-Process -Id $frontendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
