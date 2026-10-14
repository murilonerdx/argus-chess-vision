# Ambiente compartilhado pelos scripts: prefere o uv e os caches de vendor\ criados pelo install.ps1.
$__root = Split-Path -Parent $PSScriptRoot
$__vendor = Join-Path $__root "vendor"
$__uvdir = Join-Path $__vendor "tools\uv"
if (Test-Path $__uvdir) {
  $env:PATH = "$__uvdir$([IO.Path]::PathSeparator)$env:PATH"
  $env:UV_CACHE_DIR = Join-Path $__vendor "uv-cache"
  $env:UV_PYTHON_INSTALL_DIR = Join-Path $__vendor "python"
  $env:UV_PYTHON_BIN_DIR = Join-Path $__vendor "python-bin"
  $env:UV_LINK_MODE = "copy"
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  throw "uv não encontrado. Rode primeiro: install.cmd  (ou scripts\install.ps1)"
}
