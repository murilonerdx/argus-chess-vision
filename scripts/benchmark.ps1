<#
  Benchmarks reproduzíveis. Resultados em benchmark-results\<data>\ (JSON/CSV).
  -Games N controla o laço do laboratório (a spec pede 100: -Games 100).
#>
param([int]$Boards = 40, [int]$Games = 4, [string]$Suite = "all")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot "_env.ps1")  # usa vendor\tools\uv e o cache local, se instalados
$out = "benchmark-results\" + (Get-Date -Format "yyyyMMdd-HHmmss")
uv run python scripts/fetch_fixtures.py
uv run python -m argus.observability.benchmarks --suite $Suite --boards $Boards --games $Games --out $out
if ($Games -ge 10) { uv run python scripts/sandbox_loop.py --games $Games --out "$out\sandbox-loop" }
Write-Host "Relatórios em $out"
