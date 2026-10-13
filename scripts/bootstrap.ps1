<#
.SYNOPSIS
  Prepara o ambiente de desenvolvimento/execução do ARGUS no Windows 10/11 x64.
.DESCRIPTION
  1. Instala o uv (gerenciador de pacotes Python) se ausente.
  2. Cria .venv com Python 3.12 e instala dependências travadas (uv.lock), incluindo DXcam.
  3. Verifica o modelo ONNX (SHA256) e procura o Stockfish.
  4. Opcional (-InstallStockfish): baixa o Stockfish oficial (URL fixa) para .\engines e MOSTRA o
     SHA256 para você conferir na página de release. Nada é executado após o download.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
  powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1 -InstallStockfish
#>
param(
  [switch]$InstallStockfish,
  [string]$StockfishUrl = "https://github.com/official-stockfish/Stockfish/releases/download/sf_17.1/stockfish-windows-x86-64-avx2.zip"
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "Instalando uv (https://docs.astral.sh/uv/)..."
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

uv python install 3.12
uv sync --python 3.12
if ($LASTEXITCODE -ne 0) { throw "uv sync falhou" }

if ($InstallStockfish) {
  New-Item -ItemType Directory -Force -Path engines | Out-Null
  $zip = "engines\stockfish.zip"
  Write-Host "Baixando Stockfish de $StockfishUrl"
  Invoke-WebRequest -Uri $StockfishUrl -OutFile $zip
  $hash = (Get-FileHash $zip -Algorithm SHA256).Hash
  Write-Host "SHA256 do arquivo baixado: $hash"
  Write-Host "Confira este hash na página oficial de release antes de usar."
  Expand-Archive -Force $zip -DestinationPath engines
  Remove-Item $zip
}

uv run python -c "from argus.bootstrap import Services; [print(('OK ' if h.ok else '!! ') + h.component + ': ' + h.detail) for h in Services().health()]"
Write-Host ""
Write-Host "Pronto. Inicie com: scripts\dev.ps1   (ou: uv run argus)"
