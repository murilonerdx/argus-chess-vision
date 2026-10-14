<#
.SYNOPSIS
  Instalador completo do ARGUS Chess Vision: baixa TUDO de uma vez e guarda em .\vendor\.
.DESCRIPTION
  Baixa e instala, numa única execução:
    1. uv (gerenciador de pacotes)          -> vendor\tools\uv\         (SHA256 fixo)
    2. Python 3.12 gerenciado pelo uv        -> vendor\python\
    3. Todas as dependências Python (uv.lock, inclusive DXcam no Windows, testes e lint)
                                             -> .venv\  (cache em vendor\uv-cache\)
    4. Stockfish 17.1 oficial (AVX2 -> SSE4.1 -> x86-64, escolhido testando o binário)
                                             -> engines\  (SHA256 fixo)
    5. Capturas de teste do fenshot (commit fixo + SHA256) -> tests\fixtures\external\
  Tudo o que é baixado fica em vendor\ (e engines\). Rodar o script de novo NÃO baixa nada
  que já esteja lá com o hash correto. Para instalar em outro PC sem internet, copie a pasta
  do projeto inteira (com vendor\) e rode:  scripts\install.ps1 -Offline
.PARAMETER Offline
  Não acessa a internet: usa somente o que já está em vendor\ e engines\.
.PARAMETER SkipStockfish
  Não instala o Stockfish (o reconhecimento funciona; sem recomendações).
.PARAMETER SkipFixtures
  Não baixa as capturas de teste do fenshot.
.PARAMETER WithPackaging
  Também instala o PyInstaller (para scripts\package.ps1).
.PARAMETER Shortcut
  Cria um atalho "ARGUS Chess Vision" na Área de Trabalho (Windows).
.PARAMETER WithMaia
  Também instala o Maia (bots que jogam como humanos de ~1100/1500/1900): lc0 v0.31.2 oficial
  (CPU, dnnl) e os pesos maia-1100/1500/1900 do CSSLab (GPL-3.0), com SHA256 fixo, em engines\.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Shortcut
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Offline
#>
param(
  [switch]$Offline,
  [switch]$SkipStockfish,
  [switch]$SkipFixtures,
  [switch]$WithPackaging,
  [switch]$Shortcut,
  [switch]$WithMaia
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # Invoke-WebRequest fica muito mais rápido sem barra
$started = Get-Date

# ----------------------------------------------------------------- plataforma
$OnWindows = ($PSVersionTable.PSEdition -eq "Desktop") -or ($IsWindows -eq $true)
$OnLinux = ($IsLinux -eq $true)
if (-not ($OnWindows -or $OnLinux)) {
  throw "Plataforma não suportada por este instalador (Windows x64 ou Linux x64). No macOS: brew install uv stockfish; uv sync"
}
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Vendor = Join-Path $Root "vendor"
$Downloads = Join-Path $Vendor "downloads"
$Tools = Join-Path $Vendor "tools"
$Engines = Join-Path $Root "engines"
foreach ($d in @($Vendor, $Downloads, $Tools, $Engines)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }

# Downloads pinados (versão + SHA256 conferidos em 2026-10-13).
$UvVersion = "0.11.32"
$StockfishTag = "sf_17.1"
if ($OnWindows) {
  $UvAsset = @{ File = "uv-x86_64-pc-windows-msvc.zip"; Sha = "acfde570451cfdb8689fa159a138ee805ba4e241c466432750302c86254b0984" }
  $StockfishAssets = @(
    @{ File = "stockfish-windows-x86-64-avx2.zip"; Sha = "92a77f8d8116b4331696eeb7b232bd03db30d6641a6ce1be1759478b8931d28b" },
    @{ File = "stockfish-windows-x86-64-sse41-popcnt.zip"; Sha = "f249cf71dcbc4de182bb1c55d12024f742718438e165456d2f39cd8d371b6885" },
    @{ File = "stockfish-windows-x86-64.zip"; Sha = "8b5c6ebd90684ea0900729d955eb9a426557b5f88fa05772404ac7bbe8e9b5cb" }
  )
  $Exe = ".exe"
} else {
  $UvAsset = @{ File = "uv-x86_64-unknown-linux-gnu.tar.gz"; Sha = "aab924fd522efd06f1c5f3b93a243864fc453132c94b2dc49f1371b528a4b967" }
  $StockfishAssets = @(
    @{ File = "stockfish-ubuntu-x86-64-avx2.tar"; Sha = "09e953222dbe80aaea5c33dab265413b295cb8376418445c877708c61e31987d" },
    @{ File = "stockfish-ubuntu-x86-64-sse41-popcnt.tar"; Sha = "bbbbcfed2b398ebda8139b37d5a7373d0d724aa9237814cb74a21643c4b63e9e" },
    @{ File = "stockfish-ubuntu-x86-64.tar"; Sha = "4dafdd04f71e70755a327b5be258937b281e60ba87bc0a5801399908240d4a73" }
  )
  $Exe = ""
}

function Write-Step([string]$text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }

function Get-Sha256([string]$path) { (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLowerInvariant() }

function Get-Pinned([string]$url, [string]$file, [string]$sha) {
  <# Devolve o caminho local; reaproveita o cache se o hash bater, senão baixa e verifica. #>
  $dest = Join-Path $Downloads $file
  if (Test-Path $dest) {
    if ((Get-Sha256 $dest) -eq $sha) { Write-Host "    cache: $file"; return $dest }
    Write-Host "    cache inválido (hash diferente), removendo: $file"
    Remove-Item -Force $dest
  }
  if ($Offline) { throw "Modo -Offline: $file não está em vendor\downloads. Rode uma vez com internet." }
  Write-Host "    baixando: $url"
  $tmp = "$dest.part"
  Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing
  $got = Get-Sha256 $tmp
  if ($got -ne $sha) {
    Remove-Item -Force $tmp
    throw "SHA256 divergente para ${file}: esperado $sha, obtido $got. Download descartado."
  }
  Move-Item -Force $tmp $dest
  return $dest
}

function Expand-Any([string]$archive, [string]$destination) {
  New-Item -ItemType Directory -Force -Path $destination | Out-Null
  if ($archive.EndsWith(".zip")) {
    Expand-Archive -Force -Path $archive -DestinationPath $destination
  } elseif ($archive.EndsWith(".tar.gz")) {
    & tar -xzf $archive -C $destination
  } else {
    & tar -xf $archive -C $destination
  }
  if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "Falha ao extrair $archive" }
}

# ------------------------------------------------------------------- 1. uv
Write-Step "1/5 uv $UvVersion"
$UvDir = Join-Path $Tools "uv"
$Uv = Join-Path $UvDir ("uv" + $Exe)
$versionOk = $false
if (Test-Path $Uv) { $versionOk = ((& $Uv --version) -match [regex]::Escape($UvVersion)) }
if (-not $versionOk) {
  $archive = Get-Pinned "https://github.com/astral-sh/uv/releases/download/$UvVersion/$($UvAsset.File)" $UvAsset.File $UvAsset.Sha
  $tmpDir = Join-Path $Tools "uv-extract"
  if (Test-Path $tmpDir) { Remove-Item -Recurse -Force $tmpDir }
  Expand-Any $archive $tmpDir
  if (Test-Path $UvDir) { Remove-Item -Recurse -Force $UvDir }
  New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
  Get-ChildItem -Recurse -File $tmpDir | ForEach-Object { Copy-Item $_.FullName $UvDir }
  Remove-Item -Recurse -Force $tmpDir
  if (-not $OnWindows) { & chmod +x (Join-Path $UvDir "uv") (Join-Path $UvDir "uvx") }
} else {
  Write-Host "    já instalado: $Uv"
}
& $Uv --version

# Tudo que o uv baixar fica dentro de vendor\ (reaproveitado nas próximas instalações).
$env:UV_CACHE_DIR = Join-Path $Vendor "uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Vendor "python"
$env:UV_PYTHON_BIN_DIR = Join-Path $Vendor "python-bin"  # não mexe no PATH/perfil do usuário
$env:UV_LINK_MODE = "copy"
if ($Offline) { $env:UV_OFFLINE = "1" } else { Remove-Item Env:UV_OFFLINE -ErrorAction SilentlyContinue }

# ---------------------------------------------------------------- 2. Python
Write-Step "2/5 Python 3.12 (gerenciado pelo uv)"
& $Uv python install 3.12
if ($LASTEXITCODE -ne 0) { throw "uv python install falhou" }

# ------------------------------------------------------------ 3. dependências
Write-Step "3/5 Dependências Python (uv.lock)"
$syncArgs = @("sync", "--python", "3.12", "--managed-python", "--frozen", "--all-groups")
if ($WithPackaging) { $syncArgs += @("--extra", "package") }
& $Uv @syncArgs
if ($LASTEXITCODE -ne 0) { throw "uv sync falhou" }

# --------------------------------------------------------------- 4. Stockfish
$StockfishPath = Join-Path $Engines ("stockfish" + $Exe)
function Test-Engine([string]$path) {
  if (-not (Test-Path $path)) { return $false }
  try {
    $out = "uci`nquit`n" | & $path 2>$null
    return (($out -join "`n") -match "uciok")
  } catch { return $false }
}
if ($SkipStockfish) {
  Write-Step "4/5 Stockfish: pulado (-SkipStockfish)"
} elseif (Test-Engine $StockfishPath) {
  Write-Step "4/5 Stockfish: já instalado ($StockfishPath)"
} else {
  Write-Step "4/5 Stockfish 17.1 (GPLv3, processo separado)"
  $installed = $false
  foreach ($asset in $StockfishAssets) {
    $archive = Get-Pinned "https://github.com/official-stockfish/Stockfish/releases/download/$StockfishTag/$($asset.File)" $asset.File $asset.Sha
    $tmpDir = Join-Path $Engines "_extract"
    if (Test-Path $tmpDir) { Remove-Item -Recurse -Force $tmpDir }
    Expand-Any $archive $tmpDir
    $bin = Get-ChildItem -Recurse -File $tmpDir | Where-Object { $_.Name -like "stockfish-*" -and $_.Extension -in @("", ".exe") } | Select-Object -First 1
    $license = Get-ChildItem -Recurse -File $tmpDir | Where-Object { $_.Name -eq "Copying.txt" } | Select-Object -First 1
    if ($null -eq $bin) { Remove-Item -Recurse -Force $tmpDir; throw "Binário não encontrado em $($asset.File)" }
    Copy-Item -Force $bin.FullName $StockfishPath
    if ($license) { Copy-Item -Force $license.FullName (Join-Path $Engines "Stockfish-COPYING.txt") }
    Remove-Item -Recurse -Force $tmpDir
    if (-not $OnWindows) { & chmod +x $StockfishPath }
    if (Test-Engine $StockfishPath) {
      Write-Host "    ok: $($asset.File) funciona neste processador"
      $installed = $true
      break
    }
    Write-Host "    $($asset.File) não roda neste processador; tentando a próxima variante"
  }
  if (-not $installed) { throw "Nenhuma variante do Stockfish funcionou neste processador" }
}

# --------------------------------------------------------------- 4b. Maia (opcional)
$MaiaWeights = @(
  @{ File = "maia-1100.pb.gz"; Sha = "e1cf1cd0c96b8a4fa6a275f4b9fd54ed1ffebf9fe44641b9fceded310e9619c4" },
  @{ File = "maia-1500.pb.gz"; Sha = "35ab6f20421d59e1df3b17c5a5016947af4c6761368ef84044a9a9c7619a9a00" },
  @{ File = "maia-1900.pb.gz"; Sha = "e2f565f42d7cd9f122557e6dc4eb84e5bbaedceda1d404dc485d3611c7c97a12" }
)
if ($WithMaia) {
  Write-Step "4b Maia (lc0 + redes humanas 1100/1500/1900, GPL-3.0)"
  $MaiaDir = Join-Path $Engines "maia"
  $Lc0Dir = Join-Path $Engines "lc0"
  New-Item -ItemType Directory -Force -Path $MaiaDir, $Lc0Dir | Out-Null
  foreach ($w in $MaiaWeights) {
    $file = Get-Pinned "https://github.com/CSSLab/maia-chess/releases/download/v1.0/$($w.File)" $w.File $w.Sha
    Copy-Item -Force $file (Join-Path $MaiaDir $w.File)
  }
  if ($OnWindows) {
    $lc0Zip = Get-Pinned "https://github.com/LeelaChessZero/lc0/releases/download/v0.31.2/lc0-v0.31.2-windows-cpu-dnnl.zip" `
      "lc0-v0.31.2-windows-cpu-dnnl.zip" "d4de6545a3d7668f6c7419a2507252eb43ac46d7d730817088a9106d093214f3"
    $tmp = Join-Path $Downloads "lc0-extract"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Any $lc0Zip $tmp
    Get-ChildItem $tmp -File | Where-Object { $_.Extension -in ".exe", ".dll" -or $_.Name -like "*LICENSE*" -or $_.Name -eq "COPYING" } |
      ForEach-Object { Copy-Item -Force $_.FullName $Lc0Dir }
    Write-Host "    lc0 em $Lc0Dir"
  } else {
    Write-Host "    Linux: compile o lc0 com scripts/install.sh --with-maia (não há binário oficial)" -ForegroundColor Yellow
  }
}

# --------------------------------------------------------------- 5. fixtures
if ($SkipFixtures -or $Offline) {
  Write-Step "5/5 Capturas de teste: puladas"
} else {
  Write-Step "5/5 Capturas de teste do fenshot (commit fixo + SHA256)"
  & $Uv run --frozen python scripts/fetch_fixtures.py
  if ($LASTEXITCODE -ne 0) { Write-Host "    aviso: algumas capturas não foram baixadas (os testes correspondentes serão pulados)" -ForegroundColor Yellow }
}

# --------------------------------------------------------------- verificação
Write-Step "Verificando componentes"
$env:ARGUS_STOCKFISH = $(if (Test-Path $StockfishPath) { $StockfishPath } else { "" })
& $Uv run --frozen python -c "from argus.bootstrap import Services; import sys; items = Services().health(); [print(('  OK ' if h.ok else '  -- ') + h.component + ': ' + h.detail) for h in items]; sys.exit(0 if all(h.ok for h in items if h.component in ('Classificador ONNX', 'Stockfish')) else 1)"
$healthy = ($LASTEXITCODE -eq 0)

if ($Shortcut -and $OnWindows) {
  $pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
  $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "ARGUS Chess Vision.lnk"
  $shell = New-Object -ComObject WScript.Shell
  $s = $shell.CreateShortcut($lnk)
  $s.TargetPath = $pythonw
  $s.Arguments = "-m argus"
  $s.WorkingDirectory = $Root
  $s.Save()
  Write-Host "Atalho criado: $lnk"
}

$size = (Get-ChildItem -Recurse -File $Vendor | Measure-Object -Property Length -Sum).Sum / 1MB
$elapsed = [int]((Get-Date) - $started).TotalSeconds
Write-Host ""
Write-Host ("Instalação concluída em {0}s. Cache local em vendor\ ({1:N0} MB) — reinstalações não baixam de novo." -f $elapsed, $size) -ForegroundColor Green
if (-not $healthy) { Write-Host "Atenção: algum componente essencial não passou na verificação acima." -ForegroundColor Yellow }
if ($OnWindows) {
  Write-Host "Iniciar:  scripts\dev.ps1    (ou duplo clique em run.cmd)"
} else {
  Write-Host "Iniciar:  vendor/tools/uv/uv run argus"
}
if (-not $healthy) { exit 1 }
