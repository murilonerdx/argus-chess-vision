"""Baixa as capturas de teste do fenshot (MIT) num commit fixo, verificando SHA256.

As imagens são capturas de sites de terceiros incluídas no repositório MIT do fenshot;
por cautela NÃO são versionadas aqui — apenas baixadas para testes/benchmarks locais.
Uso: python scripts/fetch_fixtures.py [--dest tests/fixtures/external/fenshot]
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

COMMIT = "204f4ae8603530b1c32eaafdf77f4af20a8a9af9"
BASE = f"https://raw.githubusercontent.com/scoriiu/fenshot/{COMMIT}/packages/fenshot/tests/fixtures/"
FILES = {
    "chesscom-italian-white.png": "30804409987f645852e1e7f94e69e1cfd3e790b7daee3c5971ae77082da7f4f9",
    "fen2image-italian.png": "b3f6de0d879fc08355846eab1618ef4e402f7293a2ac0d2cca52ab36b3faf0e7",
    "lichess-italian-black.png": "949af1973717b177089822cb130941a211f792fb0f9e17fc4880c7545712a57d",
    "lichess-italian-horsey.png": "a1c44654d64cd5db949faea65dbf9db11137efef60a04e5f72c0c6fbdad86811",
    "lichess-queens-only-board-marble.png": "7c0ebdccf37c2e9f31d8cec8d3d0c5bd2013e013da6eaa3ec47f192e0944c8fa",
    "pale-blue-tds-board.png": "f612d076376597e47f845a39405c8056aec7b6bf35f5e59e8e00937c5d267b86",
    "reddit-chrome-no-board.png": "bb81e462958e37224497f1286d641783d889b9a35aa3abf7ad23e83a23287c6a",
    "reddit-page-board.png": "024b9d3f898de0dff208c419b06a68c50b6c3d0dff5d78b89024dbc402e90f7a",
    "whole-screen-two-boards.png": "a05ee21bec0b4d6cb6e5a1d9bde28338a679fbd958749fee63dd0732a63c1ecc",
    "testset-manifest.json": None,
}


def fetch(dest: Path) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    failures = 0
    for name, sha in FILES.items():
        target = dest / name
        if target.is_file() and (sha is None or hashlib.sha256(target.read_bytes()).hexdigest() == sha):
            continue
        try:
            with urllib.request.urlopen(BASE + name, timeout=30) as r:
                data = r.read()
        except Exception as exc:
            print(f"falhou {name}: {exc}", file=sys.stderr)
            failures += 1
            continue
        if sha is not None and hashlib.sha256(data).hexdigest() != sha:
            print(f"HASH DIVERGENTE {name}: arquivo descartado", file=sys.stderr)
            failures += 1
            continue
        target.write_bytes(data)
        print(f"ok {name}")
    return failures


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--dest", default=str(Path(__file__).resolve().parents[1] / "tests/fixtures/external/fenshot")
    )
    raise SystemExit(1 if fetch(Path(ap.parse_args().dest)) else 0)
