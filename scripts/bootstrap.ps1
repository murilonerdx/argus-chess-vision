<#
.SYNOPSIS
  Mantido por compatibilidade: chama o instalador completo (scripts\install.ps1).
  -InstallStockfish é aceito e ignorado (o Stockfish agora é sempre instalado; use -SkipStockfish para pular).
#>
param([switch]$InstallStockfish, [Parameter(ValueFromRemainingArguments = $true)]$Rest)
& (Join-Path $PSScriptRoot "install.ps1") @Rest
exit $LASTEXITCODE
