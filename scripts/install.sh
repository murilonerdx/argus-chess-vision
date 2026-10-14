#!/usr/bin/env bash
# Instalador completo (Linux x86-64): baixa tudo de uma vez para ./vendor e reaproveita depois.
# Equivalente a scripts/install.ps1. Uso: scripts/install.sh [--offline] [--skip-stockfish] [--skip-fixtures] [--with-maia]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
OFFLINE=0; SKIP_SF=0; SKIP_FIX=0; WITH_MAIA=0
for a in "$@"; do
  case "$a" in
    --offline) OFFLINE=1 ;;
    --skip-stockfish) SKIP_SF=1 ;;
    --skip-fixtures) SKIP_FIX=1 ;;
    --with-maia) WITH_MAIA=1 ;;
    *) echo "opção desconhecida: $a" >&2; exit 2 ;;
  esac
done
[ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ] || { echo "Somente Linux x86-64 (macOS: brew install uv stockfish && uv sync)"; exit 1; }

VENDOR="$ROOT/vendor"; DL="$VENDOR/downloads"; ENGINES="$ROOT/engines"
mkdir -p "$DL" "$VENDOR/tools" "$ENGINES"
UV_VERSION=0.11.32
UV_FILE=uv-x86_64-unknown-linux-gnu.tar.gz
UV_SHA=aab924fd522efd06f1c5f3b93a243864fc453132c94b2dc49f1371b528a4b967
SF_TAG=sf_17.1
SF_ASSETS=(
  "stockfish-ubuntu-x86-64-avx2.tar 09e953222dbe80aaea5c33dab265413b295cb8376418445c877708c61e31987d"
  "stockfish-ubuntu-x86-64-sse41-popcnt.tar bbbbcfed2b398ebda8139b37d5a7373d0d724aa9237814cb74a21643c4b63e9e"
  "stockfish-ubuntu-x86-64.tar 4dafdd04f71e70755a327b5be258937b281e60ba87bc0a5801399908240d4a73"
)

step() { printf '\n==> %s\n' "$1"; }
pinned() {  # url arquivo sha -> imprime caminho local verificado
  local url="$1" file="$2" sha="$3" dest="$DL/$2"
  if [ -f "$dest" ] && [ "$(sha256sum "$dest" | cut -d' ' -f1)" = "$sha" ]; then
    echo "    cache: $file" >&2; echo "$dest"; return
  fi
  rm -f "$dest"
  [ "$OFFLINE" = 1 ] && { echo "--offline: $file ausente em vendor/downloads" >&2; exit 1; }
  echo "    baixando: $url" >&2
  curl -fsSL -o "$dest.part" "$url"
  local got; got="$(sha256sum "$dest.part" | cut -d' ' -f1)"
  [ "$got" = "$sha" ] || { rm -f "$dest.part"; echo "SHA256 divergente para $file ($got)" >&2; exit 1; }
  mv "$dest.part" "$dest"; echo "$dest"
}

step "1/5 uv $UV_VERSION"
UV="$VENDOR/tools/uv/uv"
if [ -x "$UV" ] && "$UV" --version | grep -q "$UV_VERSION"; then
  echo "    já instalado: $UV"
else
  archive="$(pinned "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$UV_FILE" "$UV_FILE" "$UV_SHA")"
  rm -rf "$VENDOR/tools/uv"; mkdir -p "$VENDOR/tools/uv"
  tar -xzf "$archive" -C "$VENDOR/tools/uv" --strip-components=1
fi
"$UV" --version
export UV_CACHE_DIR="$VENDOR/uv-cache" UV_PYTHON_INSTALL_DIR="$VENDOR/python" UV_PYTHON_BIN_DIR="$VENDOR/python-bin" UV_LINK_MODE=copy
if [ "$OFFLINE" = 1 ]; then export UV_OFFLINE=1; else unset UV_OFFLINE || true; fi

step "2/5 Python 3.12 (gerenciado pelo uv)"
"$UV" python install 3.12

step "3/5 Dependências Python (uv.lock)"
"$UV" sync --python 3.12 --managed-python --frozen --all-groups

SF="$ENGINES/stockfish"
engine_ok() { [ -x "$1" ] && printf 'uci\nquit\n' | "$1" 2>/dev/null | grep -q uciok; }
if [ "$SKIP_SF" = 1 ]; then
  step "4/5 Stockfish: pulado"
elif engine_ok "$SF"; then
  step "4/5 Stockfish: já instalado ($SF)"
else
  step "4/5 Stockfish 17.1 (GPLv3, processo separado)"
  ok=0
  for entry in "${SF_ASSETS[@]}"; do
    set -- $entry
    archive="$(pinned "https://github.com/official-stockfish/Stockfish/releases/download/$SF_TAG/$1" "$1" "$2")"
    tmp="$ENGINES/_extract"; rm -rf "$tmp"; mkdir -p "$tmp"; tar -xf "$archive" -C "$tmp"
    bin="$(find "$tmp" -type f -name 'stockfish-*' ! -name '*.*' | head -n1)"
    cp "$bin" "$SF"; chmod +x "$SF"
    lic="$(find "$tmp" -type f -name Copying.txt | head -n1)"; [ -n "$lic" ] && cp "$lic" "$ENGINES/Stockfish-COPYING.txt"
    rm -rf "$tmp"
    if engine_ok "$SF"; then echo "    ok: $1 funciona neste processador"; ok=1; break; fi
    echo "    $1 não roda neste processador; tentando a próxima variante"
  done
  [ "$ok" = 1 ] || { echo "Nenhuma variante do Stockfish funcionou" >&2; exit 1; }
fi

# Maia (opcional): pesos do CSSLab + lc0 compilado da tag oficial (não há binário Linux oficial).
if [ "$WITH_MAIA" = 1 ]; then
  step "4b Maia (lc0 v0.31.2 + redes 1100/1500/1900, GPL-3.0)"
  mkdir -p "$ENGINES/maia" "$ENGINES/lc0"
  for entry in \
    "maia-1100.pb.gz e1cf1cd0c96b8a4fa6a275f4b9fd54ed1ffebf9fe44641b9fceded310e9619c4" \
    "maia-1500.pb.gz 35ab6f20421d59e1df3b17c5a5016947af4c6761368ef84044a9a9c7619a9a00" \
    "maia-1900.pb.gz e2f565f42d7cd9f122557e6dc4eb84e5bbaedceda1d404dc485d3611c7c97a12"; do
    set -- $entry
    cp "$(pinned "https://github.com/CSSLab/maia-chess/releases/download/v1.0/$1" "$1" "$2")" "$ENGINES/maia/$1"
  done
  if [ -x "$ENGINES/lc0/lc0" ]; then
    echo "    lc0 já instalado"
  else
    command -v g++ >/dev/null || { echo "g++ é necessário para compilar o lc0" >&2; exit 1; }
    eigen="$(pinned "https://gitlab.com/libeigen/eigen/-/archive/3.4.0/eigen-3.4.0.tar.bz2" eigen-3.4.0.tar.bz2 \
      b4c198460eba6f28d34894e3a5710998818515104d6e74e5cc331ce31e46e626)"
    build="$VENDOR/lc0-build"; rm -rf "$build"; mkdir -p "$build"
    git clone -q --depth 1 --branch v0.31.2 https://github.com/LeelaChessZero/lc0.git "$build/src"
    tar -xjf "$eigen" -C "$build"
    mkdir -p "$build/pc"
    printf 'prefix=%s\nName: Eigen3\nDescription: Eigen\nVersion: 3.4.0\nCflags: -I${prefix}\n' "$build/eigen-3.4.0" > "$build/pc/eigen3.pc"
    "$UV" venv -q "$build/tools" && "$UV" pip install -q --python "$build/tools/bin/python" meson ninja
    ( cd "$build/src" && PATH="$build/tools/bin:$PATH" PKG_CONFIG_PATH="$build/pc" \
        meson setup build/release --buildtype=release -Dgtest=false -Dopenblas=false -Dmkl=false -Ddnnl=false \
          -Dopencl=false -Dcudnn=false -Dplain_cuda=false -Donednn=false -Dispc=false -Ddx=false >/dev/null \
      && PATH="$build/tools/bin:$PATH" ninja -C build/release )
    cp "$build/src/build/release/lc0" "$ENGINES/lc0/lc0"
    cp "$build/src/COPYING" "$ENGINES/lc0/COPYING"
  fi
fi

if [ "$SKIP_FIX" = 1 ] || [ "$OFFLINE" = 1 ]; then
  step "5/5 Capturas de teste: puladas"
else
  step "5/5 Capturas de teste do fenshot (commit fixo + SHA256)"
  "$UV" run --frozen python scripts/fetch_fixtures.py || echo "    aviso: algumas capturas não foram baixadas"
fi

step "Verificando componentes"
"$UV" run --frozen python -c "from argus.bootstrap import Services; import sys; items = Services().health(); [print(('  OK ' if h.ok else '  -- ') + h.component + ': ' + h.detail) for h in items]; sys.exit(0 if all(h.ok for h in items if h.component in ('Classificador ONNX', 'Stockfish')) else 1)"
echo
echo "Instalação concluída. Cache em vendor/ ($(du -sh "$VENDOR" | cut -f1)) — reinstalações não baixam de novo."
echo "Iniciar: vendor/tools/uv/uv run argus"
