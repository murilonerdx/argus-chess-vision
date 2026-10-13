# ADR 0005 — Código MIT; binários distribuídos sob GPL-3.0

**Status:** aceito (pendente revisão jurídica) · 2026-10-13

python-chess (GPL-3.0-or-later) é importado em processo; PySide6 é LGPL-3.0; Stockfish (GPL-3.0)
roda à parte. O código do ARGUS permanece MIT (compatível), mas qualquer pacote distribuído é
obra combinada sob GPL-3.0, com código-fonte correspondente, Qt em `onedir` (substituível) e
Stockfish não embutido por padrão. Ver THIRD_PARTY_NOTICES.md.
