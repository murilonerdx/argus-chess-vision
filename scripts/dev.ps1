<# Inicia o ARGUS a partir do código-fonte. Ex.: scripts\dev.ps1 -Page sandbox -Debug #>
param([string]$Page = "home", [switch]$Debug)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot "_env.ps1")  # usa vendor\tools\uv e o cache local, se instalados
$argsList = @("run", "argus", "--page", $Page)
if ($Debug) { $argsList += "--debug" }
uv @argsList
