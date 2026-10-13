<# Inicia o ARGUS a partir do código-fonte. Ex.: scripts\dev.ps1 -Page sandbox -Debug #>
param([string]$Page = "home", [switch]$Debug)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$argsList = @("run", "argus", "--page", $Page)
if ($Debug) { $argsList += "--debug" }
uv @argsList
