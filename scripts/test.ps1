<# Lint, tipos e testes. -Fast pula testes lentos (partidas completas). -Fixtures baixa as capturas reais do fenshot. #>
param([switch]$Fast, [switch]$Fixtures)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot "_env.ps1")  # usa vendor\tools\uv e o cache local, se instalados
uv run ruff check src tests scripts
if ($LASTEXITCODE -ne 0) { exit 1 }
uv run ruff format --check src tests scripts
if ($LASTEXITCODE -ne 0) { exit 1 }
uv run mypy
if ($LASTEXITCODE -ne 0) { exit 1 }
if ($Fixtures) { uv run python scripts/fetch_fixtures.py }
$env:QT_QPA_PLATFORM = "offscreen"
$marker = if ($Fast) { @("-m", "not slow") } else { @() }
uv run pytest @marker
exit $LASTEXITCODE
