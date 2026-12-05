# One-time setup on Windows. Run from the project folder in PowerShell:
#   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned   (only if scripts are blocked)
#   .\setup.ps1
Set-Location $PSScriptRoot

function Find-Python {
    # Prefer 3.12, accept 3.11 / 3.13 (all tested). Returns the full path of python.exe.
    $ErrorActionPreference = "Continue"
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "3.12", "3.11", "3.13") {
            $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
        }
    }
    foreach ($cmd in "python", "python3") {
        if (Get-Command $cmd -ErrorAction SilentlyContinue) {
            $ok = & $cmd -c "import sys; print(sys.executable if (3,11) <= sys.version_info[:2] <= (3,13) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $ok) { return $ok.Trim() }
        }
    }
    return $null
}

$base = Find-Python
if (-not $base) { Write-Host "Python 3.11-3.13 not found. Install Python 3.12 (64-bit) from python.org and re-run." -ForegroundColor Red; exit 1 }
Write-Host "Using $base"

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if ((Test-Path .venv) -and -not (Test-Path $venvPy)) { Remove-Item -Recurse -Force .venv }   # half-created venv from a failed run
if (-not (Test-Path $venvPy)) { & $base -m venv .venv }
if (-not (Test-Path $venvPy)) { Write-Host "Could not create .venv with $base" -ForegroundColor Red; exit 1 }

& $venvPy -m pip install --upgrade pip
& $venvPy -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "Package install failed - see the messages above." -ForegroundColor Red; exit 1 }

& $venvPy main.py init
& $venvPy -m pytest -q
Write-Host ""
Write-Host "Setup complete. Activate the environment in each new PowerShell window, then run:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  python main.py demo"
Write-Host "  streamlit run dashboard\app.py"
Write-Host ""
Write-Host "AI assistant: connect your own model (README > Set up your AI assistant), then check it with:" -ForegroundColor Yellow
Write-Host "  python main.py ai-check"
