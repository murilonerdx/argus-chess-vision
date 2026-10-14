<#
  Gera build Windows (PyInstaller, modo onedir para manter as DLLs Qt substituíveis — LGPL)
  e um arquivo SHA256SUMS. O Stockfish NÃO é embutido (ver THIRD_PARTY_NOTICES.md).
#>
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot "_env.ps1")  # usa vendor\tools\uv e o cache local, se instalados
uv sync --extra package
uv run pyinstaller packaging\argus.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller falhou" }
Copy-Item LICENSE, THIRD_PARTY_NOTICES.md, README.md dist\ARGUS\
$zip = "dist\ARGUS-windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path dist\ARGUS\* -DestinationPath $zip
Get-FileHash $zip -Algorithm SHA256 | ForEach-Object { "$($_.Hash)  ARGUS-windows-x64.zip" } | Set-Content dist\SHA256SUMS.txt
Write-Host "Pacote: $zip"; Get-Content dist\SHA256SUMS.txt
