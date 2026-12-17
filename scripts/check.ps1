$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    Write-Host "[1/6] Ruff static lint (server/ & tests/)..." -ForegroundColor Cyan
    python -m ruff check server/ tests/
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[2/6] Cross-layer contract check (storage/logistics/bridge)..." -ForegroundColor Cyan
    python scripts/check_contracts.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[3/6] ESLint frontend check (ui/src)..." -ForegroundColor Cyan
    npm run lint --prefix ui
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[4/6] Build frontend dist..." -ForegroundColor Cyan
    npm run build --prefix ui
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[5/6] Frontend UI smoke check..." -ForegroundColor Cyan
    node ui/smoke.mjs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[6/6] Core & Agent pytest regression suite..." -ForegroundColor Cyan
    python -m pytest tests/test_agent_sandbox.py tests/test_room_preferences.py tests/test_agent_runtime_safety.py tests/test_agent_aci_and_observability.py tests/test_agent_p1_p2.py tests/test_agent_runtime.py tests/test_logistics.py -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "`n[ALL CHECKS PASSED]" -ForegroundColor Green
} finally {
    Pop-Location
}
